"""SQL side of Phase 3: the flow's repository, the poll-answer ingestion, the Sessions page operations and the Overview numbers.

Every dashboard operation checks the role (app/cm/roles.py) and writes an audit entry, exactly like channel_store.py and
group_store.py. Every repository method ends its transaction, so a worker never sits on an open one while it waits for Telegram.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import case, distinct, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.administration.audit import audit
from app.cm import channel_store as cs
from app.cm import group_rules, roles, store
from app.cm import session_flow as flow
from app.cm import session_rules as R
from app.cm import settings_layers as layers
from app.cm.group_store import _Enq
from app.cm.lock_store import SqlLockMixin
from app.cm.jobs import make_key
from app.core.errors import ValidationFailure
from app.database.models import (CmChat, CmConceptStat, CmGroupSettings, CmJob, CmLearnerStat, CmQuestion, CmResponse, CmSession,
                                 CmSessionMessage, CmSessionSection)
from app.database.models.cm_class_models import CmClassDay
from app.database.session import sync_session

_ALLOWED_FROM = {"paused": ("scheduled", "running"), "cancelled": ("scheduled", "running", "paused"), "running": ("scheduled", "paused"),
                 "unfinished": ("running",), "done": ("running",)}


def _info(r: CmSession) -> flow.SessionInfo:
    return flow.SessionInfo(r.id, r.chat_id, r.kind, r.day, r.status, r.title, dict(r.plan), dict(r.cursor), r.step_no, r.resumes,
                            dict(r.settings), r.started_at, r.is_test, r.pause_reason, r.created_by)


def _q(r: CmQuestion) -> flow.QuestionInfo:
    return flow.QuestionInfo(r.id, r.session_id, r.section_pos, r.concept_pos, r.attempt_no, r.concept, r.type, r.text, tuple(r.options),
                             r.correct_answer, r.explanation, r.status, r.telegram_poll_id, r.message_id, r.sent_at, r.responders,
                             r.correct_count, r.skipped_count)


# ================================================================ the flow's repository
class SqlSessionRepo(SqlLockMixin, cs.SqlRepo):
    """session_flow.SessionRepo on a session. Inherits enqueue, log, audit, alert, resolve_alerts and settings from the channel
    repository, so alerts, the audit log and keyed jobs behave identically."""

    # ---- reads
    def session(self, session_id):
        r = self.s.get(CmSession, session_id, populate_existing=True)
        out = _info(r) if r is not None else None
        self.s.commit()
        return out

    def live_sessions(self):
        rows = list(self.s.scalars(select(CmSession).where(CmSession.status.in_(("scheduled", "running"))).order_by(CmSession.id)))
        out = [_info(r) for r in rows]
        self.s.commit()
        return out

    def step_job(self, chat_id, day, name):
        row = self.s.scalar(select(CmJob).where(CmJob.idempotency_key == make_key(chat_id, day, name)))
        out = (row.status, row.last_error) if row else None
        self.s.commit()
        return out

    # ---- state
    def save_cursor(self, session_id, expect_step, cursor):
        n = self.s.execute(update(CmSession).where(CmSession.id == session_id, CmSession.step_no == expect_step, CmSession.status.in_(("scheduled", "running")))
                           .values(cursor=cursor, current_section=cursor.get("sec"), current_question=cursor.get("qid"), updated_at=store.now_utc())).rowcount or 0
        self.s.commit()
        return n > 0

    def advance_to_wait(self, session_id, expect_step, cursor, run_at):
        """The cursor, the new step number and the NEXT job in one transaction: a crash cannot leave a session waiting for a job
        that was never queued, or a job for a step the session never reached."""
        row = self.s.get(CmSession, session_id, with_for_update=True, populate_existing=True)
        if row is None or row.step_no != expect_step or row.status != "running":
            self.s.rollback()
            return False
        row.cursor, row.current_section, row.current_question = cursor, cursor.get("sec"), cursor.get("qid")
        row.step_no, row.resumes, row.updated_at = expect_step + 1, 0, store.now_utc()
        store.SqlJobStore(self.s).enqueue(make_key(row.chat_id, row.day, R.step_key_name(row.id, row.step_no)), flow.KIND_STEP,
                                          {"session_id": row.id, "step": row.step_no}, row.chat_id, run_at)
        self.s.commit()
        return True

    def restart_step(self, session_id):
        n = self.s.execute(update(CmSession).where(CmSession.id == session_id).values(resumes=CmSession.resumes + 1).returning(CmSession.resumes)).scalar()
        self.s.commit()
        return int(n or 0)

    def set_status(self, session_id, status, now, reason=""):
        vals: dict[str, Any] = {"status": status, "updated_at": now}
        if status in ("paused", "cancelled"):
            vals["pause_reason"] = reason[:1000]
        if status in ("done", "unfinished", "cancelled"):
            vals["ended_at"] = now
        if status == "running":
            vals["pause_reason"] = ""
        n = self.s.execute(update(CmSession).where(CmSession.id == session_id, CmSession.status.in_(_ALLOWED_FROM[status])).values(**vals)).rowcount or 0
        self.s.commit()
        return n > 0

    def mark_started(self, session_id, now):
        n = self.s.execute(update(CmSession).where(CmSession.id == session_id, CmSession.status.in_(("scheduled", "running")))
                           .values(status="running", started_at=func.coalesce(CmSession.started_at, now), updated_at=now)).rowcount or 0
        self.s.commit()
        return n > 0

    # ---- sections
    def open_section(self, session_id, position, title, now):
        self.s.execute(pg_insert(CmSessionSection).values(session_id=session_id, position=position, title=title[:100], status="running", started_at=now)
                       .on_conflict_do_nothing(index_elements=[CmSessionSection.session_id, CmSessionSection.position]))
        self.s.commit()

    def add_section_loop(self, session_id, position):
        self.s.execute(update(CmSessionSection).where(CmSessionSection.session_id == session_id, CmSessionSection.position == position)
                       .values(loops_used=CmSessionSection.loops_used + 1))
        self.s.commit()

    def close_section(self, session_id, position, mastery, now):
        self.s.execute(update(CmSessionSection).where(CmSessionSection.session_id == session_id, CmSessionSection.position == position)
                       .values(status="done", mastery_rate=mastery, ended_at=now))
        self.s.commit()

    def section_results(self, session_id, position, min_responders):
        rows = list(self.s.scalars(select(CmQuestion).where(CmQuestion.session_id == session_id, CmQuestion.section_pos == position, CmQuestion.status == "closed")
                                   .order_by(CmQuestion.concept_pos, CmQuestion.attempt_no)))
        flagged = {c.concept for c in self.s.scalars(select(CmConceptStat).where(CmConceptStat.flagged_session_id == session_id, CmConceptStat.flagged.is_(True)))}
        last: dict[int, CmQuestion] = {r.concept_pos: r for r in rows}
        out = [R.ConceptResult(q.concept, R.pct(q.correct_count, q.responders) if q.responders >= min_responders else None, q.responders,
                               q.attempt_no - 1, R.norm_concept(q.concept) in flagged) for q in last.values()]
        self.s.commit()
        return out

    # ---- questions
    def get_or_create_question(self, session_id, sec, con, attempt, concept, spec, now):
        def find():
            return self.s.scalar(select(CmQuestion).where(CmQuestion.session_id == session_id, CmQuestion.section_pos == sec,
                                                          CmQuestion.concept_pos == con, CmQuestion.attempt_no == attempt))
        row = find()
        if row is None:
            section_id = self.s.scalar(select(CmSessionSection.id).where(CmSessionSection.session_id == session_id, CmSessionSection.position == sec))
            self.s.execute(pg_insert(CmQuestion).values(session_id=session_id, section_id=section_id, section_pos=sec, concept_pos=con, attempt_no=attempt,
                                                        concept=concept[:80], type=spec["type"], text=spec["text"], options=list(spec["options"]),
                                                        correct_answer=spec["correct"], marking_rule=R.MARKING_RULE, explanation=spec.get("explanation", ""),
                                                        status="new")
                           .on_conflict_do_nothing(constraint="uq_cm_questions_attempt"))
            row = find()
        out = _q(row)
        self.s.commit()
        return out

    def question(self, question_id):
        r = self.s.get(CmQuestion, question_id, populate_existing=True)
        out = _q(r) if r is not None else None
        self.s.commit()
        return out

    def mark_poll_sent(self, piece_id, question_id, message_id, poll_id, now):
        """The message row and the question row change together, so 'the poll was sent' and 'the question is open' can never disagree."""
        self.s.execute(update(CmQuestion).where(CmQuestion.id == question_id, CmQuestion.status == "new")
                       .values(status="open", telegram_poll_id=poll_id, message_id=message_id, sent_at=now))
        self.s.execute(update(CmSessionMessage).where(CmSessionMessage.id == piece_id).values(status="sent", message_id=message_id, sent_at=now))
        self.s.commit()

    def close_question(self, question_id, now, void):
        """Evaluate a question once. The row is locked, so the evaluation and any answer being recorded take turns; a second call
        finds it closed and returns what the first one stored, so nothing is counted twice."""
        q = self.s.get(CmQuestion, question_id, with_for_update=True, populate_existing=True)
        if q.status in ("closed", "void"):
            out = _q(q)
            self.s.commit()
            return out
        if void:
            q.status, q.closed_at = "void", now
            out = _q(q)
            self.s.commit()
            return out
        sess = self.s.get(CmSession, q.session_id)
        answered = {r.learner_id: r for r in self.s.scalars(select(CmResponse).where(CmResponse.question_id == q.id))}
        earlier = set(self.s.scalars(select(distinct(CmResponse.learner_id)).join(CmQuestion, CmQuestion.id == CmResponse.question_id)
                                     .where(CmQuestion.session_id == q.session_id, CmQuestion.id != q.id, CmResponse.skipped.is_(False))))
        skipped = earlier - set(answered)
        for lid in skipped:                                   # someone who took part earlier and did not answer this one
            self.s.add(CmResponse(question_id=q.id, learner_id=lid, answer=None, correct_answer=q.correct_answer, is_correct=False,
                                  response_seconds=None, attempt_no=q.attempt_no, skipped=True, answered_at=now))
        real = [r for r in answered.values() if not r.skipped]
        right = sum(1 for r in real if r.is_correct)
        q.status, q.closed_at, q.responders, q.correct_count, q.skipped_count = "closed", now, len(real), right, len(skipped)
        self.s.flush()
        if real:
            stmt = pg_insert(CmConceptStat).values(chat_id=sess.chat_id, concept=R.norm_concept(q.concept), label=q.concept, attempts=len(real), correct=right, last_seen=now)
            self.s.execute(stmt.on_conflict_do_update(index_elements=[CmConceptStat.chat_id, CmConceptStat.concept],
                                                      set_={"attempts": CmConceptStat.attempts + len(real), "correct": CmConceptStat.correct + right, "last_seen": now}))
            self._learner_stats(sess, real, now)
        out = _q(q)
        self.s.commit()
        return out

    def _learner_stats(self, sess: CmSession, real: list[CmResponse], now: datetime) -> None:
        for r in real:
            stmt = pg_insert(CmLearnerStat).values(learner_id=r.learner_id, chat_id=sess.chat_id, answered=1, correct=1 if r.is_correct else 0,
                                                   accuracy=100.0 if r.is_correct else 0.0, strengths=[], weaknesses=[], updated_at=now)
            self.s.execute(stmt.on_conflict_do_update(index_elements=[CmLearnerStat.learner_id, CmLearnerStat.chat_id],
                                                      set_={"answered": CmLearnerStat.answered + 1, "correct": CmLearnerStat.correct + (1 if r.is_correct else 0), "updated_at": now}))
        self.s.flush()
        ids = [r.learner_id for r in real]
        rows = self.s.execute(select(CmResponse.learner_id, CmQuestion.concept, func.count(), func.sum(case((CmResponse.is_correct.is_(True), 1), else_=0)))
                              .join(CmQuestion, CmQuestion.id == CmResponse.question_id).join(CmSession, CmSession.id == CmQuestion.session_id)
                              .where(CmSession.chat_id == sess.chat_id, CmResponse.learner_id.in_(ids), CmResponse.skipped.is_(False), CmQuestion.status == "closed")
                              .group_by(CmResponse.learner_id, CmQuestion.concept)).all()
        per: dict[int, dict[str, tuple[int, int]]] = {}
        for lid, concept, n, ok in rows:
            per.setdefault(lid, {})[concept] = (int(n), int(ok or 0))
        from app.cm.assign_store import assignment_tallies                      # Phase 5: the homework counts toward strengths and areas to improve too
        for lid, tally in assignment_tallies(self.s, sess.chat_id, ids).items():
            for concept, (n, ok) in tally.items():
                old = per.setdefault(lid, {}).get(concept, (0, 0))
                per[lid][concept] = (old[0] + n, old[1] + ok)
        for ls in self.s.scalars(select(CmLearnerStat).where(CmLearnerStat.chat_id == sess.chat_id, CmLearnerStat.learner_id.in_(ids)).with_for_update()):
            strong, weak = R.strengths_weaknesses(per.get(ls.learner_id, {}), int(sess.settings["mastery_threshold"]))
            ls.accuracy, ls.strengths, ls.weaknesses = round(ls.correct * 100 / ls.answered, 1) if ls.answered else 0.0, strong, weak

    # ---- the message outbox
    def piece(self, session_id, key, kind, text, payload):
        self.s.execute(pg_insert(CmSessionMessage).values(session_id=session_id, msg_key=key, kind=kind, text=text, payload=payload, status="pending")
                       .on_conflict_do_nothing(index_elements=[CmSessionMessage.msg_key]))
        r = self.s.scalar(select(CmSessionMessage).where(CmSessionMessage.msg_key == key))
        out = flow.PieceInfo(r.id, r.msg_key, r.kind, r.text, dict(r.payload), r.status)
        self.s.commit()
        return out

    def claim_piece(self, piece_id):
        n = self.s.execute(update(CmSessionMessage).where(CmSessionMessage.id == piece_id, CmSessionMessage.status == "pending").values(status="sending")).rowcount or 0
        self.s.commit()
        return n > 0

    def mark_piece(self, piece_id, status, *, message_id=None, error=""):
        vals: dict[str, Any] = {"status": status, "error": error[:300]}
        if message_id is not None:
            vals["message_id"] = message_id
        if status == "sent":
            vals["sent_at"] = store.now_utc()
        self.s.execute(update(CmSessionMessage).where(CmSessionMessage.id == piece_id).values(**vals))
        self.s.commit()

    # ---- concepts that need revising
    def flag_concept(self, chat_id, concept, reason, session_id, now):
        stmt = pg_insert(CmConceptStat).values(chat_id=chat_id, concept=R.norm_concept(concept), label=concept[:80], flagged=True, flag_reason=reason[:500],
                                               flagged_at=now, flagged_session_id=session_id)
        self.s.execute(stmt.on_conflict_do_update(index_elements=[CmConceptStat.chat_id, CmConceptStat.concept],
                                                  set_={"flagged": True, "flag_reason": reason[:500], "flagged_at": now, "flagged_session_id": session_id}))
        self.s.commit()

    def unflag_concept(self, chat_id, concept, now):
        self.s.execute(update(CmConceptStat).where(CmConceptStat.chat_id == chat_id, CmConceptStat.concept == R.norm_concept(concept), CmConceptStat.flagged.is_(True))
                       .values(flagged=False, flag_reason=""))
        self.s.commit()

    def summary_inputs(self, session_id):
        qs = list(self.s.scalars(select(CmQuestion).where(CmQuestion.session_id == session_id, CmQuestion.status == "closed")
                                 .order_by(CmQuestion.section_pos, CmQuestion.concept_pos, CmQuestion.attempt_no)))
        participants = self.s.scalar(select(func.count(distinct(CmResponse.learner_id))).join(CmQuestion, CmQuestion.id == CmResponse.question_id)
                                     .where(CmQuestion.session_id == session_id, CmResponse.skipped.is_(False))) or 0
        flagged = [c.label for c in self.s.scalars(select(CmConceptStat).where(CmConceptStat.flagged_session_id == session_id, CmConceptStat.flagged.is_(True)))]
        out = {"questions": [{"concept": q.concept, "attempt": q.attempt_no, "text": q.text, "responders": q.responders, "correct": q.correct_count} for q in qs],
               "participants": int(participants), "flagged": flagged}
        self.s.commit()
        return out


@contextmanager
def repo_session():
    with sync_session() as s:
        yield SqlSessionRepo(s)


# ================================================================ a learner's answer (the `poll_answer` update)
def record_answer(session, ev: R.AnswerEvent) -> str:
    """Store one answer. 'recorded' | 'unknown_poll' | 'closed' | 'late' | 'ignored' | 'duplicate'. The question row is read with a
    share lock and closed with an exclusive one, so an answer is either in the tally or turned away, never lost in between."""
    q = session.scalar(select(CmQuestion).where(CmQuestion.telegram_poll_id == ev.poll_id).with_for_update(read=True))
    if q is None:
        return "unknown_poll"
    if q.status != "open":
        return "closed"
    sess = session.get(CmSession, q.session_id)
    window = int(sess.settings["question_seconds"]) + R.ANSWER_GRACE_SECONDS
    if q.sent_at is not None and ev.received_at > q.sent_at + timedelta(seconds=window):
        return "late"
    marked = R.mark_answer(list(q.options), q.correct_answer, list(ev.option_ids))
    if marked is None:
        return "ignored"                                      # a retracted vote, or more than one choice
    answer, ok = marked
    seconds = max(0.0, (ev.received_at - q.sent_at).total_seconds()) if q.sent_at else None
    got = session.execute(pg_insert(CmResponse).values(question_id=q.id, learner_id=ev.learner_id, answer=answer, correct_answer=q.correct_answer, is_correct=ok,
                                                       response_seconds=seconds, attempt_no=q.attempt_no, skipped=False, answered_at=ev.received_at)
                          .on_conflict_do_nothing(constraint="uq_cm_responses_once").returning(CmResponse.id)).first()
    if got is None:
        return "duplicate"
    stmt = pg_insert(CmLearnerStat).values(learner_id=ev.learner_id, chat_id=sess.chat_id, username_snapshot=(ev.username or None), strengths=[], weaknesses=[], updated_at=ev.received_at)
    session.execute(stmt.on_conflict_do_update(index_elements=[CmLearnerStat.learner_id, CmLearnerStat.chat_id], set_={"username_snapshot": ev.username or CmLearnerStat.username_snapshot}))
    return "recorded"


def handle_answer_sync(ev: R.AnswerEvent) -> str:
    """Run in a worker thread by the bot handler. Its own session; raises on a database failure so Telegram retries the update."""
    with sync_session() as s:
        out = record_answer(s, ev)
        s.commit()
    return out


def active_session_ids() -> set[int]:
    """For startup recovery: a chat locked by a session that is still running or paused must NOT be unlocked behind its back."""
    with sync_session() as s:
        return set(s.scalars(select(CmSession.id).where(CmSession.status.in_(("running", "paused")))))


def watch_sessions() -> dict[str, int]:
    """Every minute (and so at every start): queue what a live session is missing, pause what cannot go on."""
    with repo_session() as repo:
        return flow.watch(repo, store.now_utc())


# ================================================================ dashboard operations
def _need(role: str, capability: str) -> None:
    roles.require(role, capability)


def _row(session, session_id: int) -> CmSession:
    r = session.get(CmSession, session_id, with_for_update=True)
    if r is None:
        raise ValidationFailure("That session does not exist.")
    return r


def _cancel_jobs(session, r: CmSession, why: str) -> int:
    like = f"{r.chat_id}:{r.day.isoformat()}:s{r.id}.%"
    return session.execute(update(CmJob).where(CmJob.idempotency_key.like(like), CmJob.status.in_(("pending", "retry")))
                           .values(status="cancelled", last_error=why[:300], locked_at=None)).rowcount or 0


def create_session(session, actor: str, role: str, chat_id: int, plan_raw: Any, kind: str = "class", title: str = "", time_limit_minutes: str | int | None = None,
                   is_test: bool = True) -> tuple[int, list[str]]:
    """Start a session in a group. Returns (its id, warnings about the plan). It runs within a minute, on the job engine."""
    _need(role, "group.control")
    if kind not in R.GROUP_RUN_KINDS:
        raise ValidationFailure("This engine runs class and sound sessions in a group. Mock tests and exams are taken privately (Phase 7).")
    chat = session.get(CmChat, chat_id, with_for_update=True)
    gs = session.get(CmGroupSettings, chat_id)
    if chat is None or chat.type not in group_rules.GROUP_TYPES or gs is None:
        raise ValidationFailure("Choose a group the bot is connected to.")
    gate = group_rules.automation_gate(chat.type, chat.status, gs.active, gs.ready)
    if gate:
        raise ValidationFailure(f"Nothing can run in this group right now: {gate}.")
    live = session.scalar(select(CmSession).where(CmSession.chat_id == chat_id, CmSession.status.in_(R.LIVE_STATUSES)))
    if live is not None:
        raise ValidationFailure(f"'{live.title}' is already {live.status} in this group. Finish or cancel it first.")
    try:
        plan = R.validate_plan(plan_raw)
    except ValueError as exc:
        raise ValidationFailure(str(exc)) from None
    if title.strip():
        plan["title"] = " ".join(title.split())[:R.TITLE_MAX]
    limit = None
    if str(time_limit_minutes or "").strip():
        try:
            limit = layers._int_range(15, 720)(time_limit_minutes)
        except ValueError as exc:
            raise ValidationFailure("Time limit: " + str(exc)) from None
    now = store.now_utc()
    cfg = store.effective(session, chat_id, now)
    settings = R.session_settings(cfg, kind, limit)
    day = layers.local_now(chat.timezone, now).date() if layers.valid_timezone(chat.timezone) else now.date()
    row = CmSession(chat_id=chat_id, kind=kind, day=day, status="scheduled", title=plan["title"], plan=plan, cursor={"phase": "start", "sec": 0, "con": 0, "att": 1},
                    settings=settings, is_test=is_test, created_by=actor, created_at=now, updated_at=now)
    session.add(row)
    session.flush()
    flow.enqueue_start(_Enq(session), row.id, chat_id, day, now)
    audit(session, actor, "cm.session.create", f"session:{row.id}", None, {"chat": chat_id, "kind": kind, "title": plan["title"], "test": is_test, **R.plan_counts(plan), "settings": settings})
    store.log_activity(session, chat_id, "session.created", {"session": row.id, "by": actor, "test": is_test})
    return row.id, R.plan_warnings(plan, settings["max_reteach_loops"])


def pause_session(session, actor: str, role: str, session_id: int) -> None:
    """Nothing runs until it is resumed. Waiting jobs are cancelled, so a resume is the only thing that can start it again."""
    _need(role, "group.control")
    r = _row(session, session_id)
    if r.status not in ("scheduled", "running"):
        raise ValidationFailure(f"A session that is {r.status} cannot be paused.")
    before = {"status": r.status}
    r.status, r.pause_reason, r.updated_at = "paused", f"Paused by {actor}.", store.now_utc()
    n = _cancel_jobs(session, r, f"Cancelled: the session was paused by {actor}.")
    audit(session, actor, "cm.session.pause", f"session:{r.id}", before, {"status": "paused", "jobs_cancelled": n})
    store.log_activity(session, r.chat_id, "session.paused", {"session": r.id, "by": actor})
    if r.settings.get("lock"):                                           # Phase 4: a paused class opens the group; a resume closes it again
        store.request_unlock(session, r.chat_id, actor, "the class was paused")


def resume_session(session, actor: str, role: str, session_id: int) -> None:
    _need(role, "group.control")
    r = _row(session, session_id)
    if r.status != "paused":
        raise ValidationFailure(f"A session that is {r.status} cannot be resumed.")
    chat = session.get(CmChat, r.chat_id)
    gs = session.get(CmGroupSettings, r.chat_id)
    gate = group_rules.automation_gate(chat.type, chat.status, gs.active if gs else True, gs.ready if gs else False)
    if gate:
        raise ValidationFailure(f"It cannot resume yet: {gate}. Fix that first (see the Groups page).")
    now = store.now_utc()
    r.status, r.pause_reason, r.resumes, r.updated_at = "running", "", r.resumes + 1, now
    session.flush()
    flow.enqueue_resume(_Enq(session), _info(r), now)
    for t in ("session_paused", "session_start_blocked"):
        _resolve(session, t, r.chat_id, f"Resumed by {actor}.")
    audit(session, actor, "cm.session.resume", f"session:{r.id}", {"status": "paused"}, {"status": "running", "step": r.step_no, "cursor": r.cursor})
    store.log_activity(session, r.chat_id, "session.resumed", {"session": r.id, "by": actor, "cursor": r.cursor})


def restart_session(session, actor: str, role: str, session_id: int) -> None:
    """Recovery tool: a session that is 'running' (or 'scheduled' and overdue) but has stopped moving is queued again from its saved cursor.

    It is the same mechanism as a resume: the waiting jobs are cancelled, the step counter's `resumes` goes up (so the new job has a new key and cannot collide with the old one),
    and the step is queued again. Every message the session sends is a tracked piece, so nothing that was already sent is sent twice; a piece the dead process was sending is
    left 'unconfirmed' and raises its own alert (Phase 9). A paused session is resumed, not restarted; a finished or cancelled one cannot be restarted."""
    _need(role, "recovery.run")
    r = _row(session, session_id)
    if r.status == "paused":
        raise ValidationFailure("This session is paused. Use Resume on the Sessions page.")
    if r.status not in ("scheduled", "running"):
        raise ValidationFailure(f"A session that is {r.status} cannot be restarted.")
    chat = session.get(CmChat, r.chat_id)
    gs = session.get(CmGroupSettings, r.chat_id)
    gate = group_rules.automation_gate(chat.type, chat.status, gs.active if gs else True, gs.ready if gs else False)
    if gate:
        raise ValidationFailure(f"It cannot restart yet: {gate}. Fix that first (see the Groups page).")
    now = store.now_utc()
    before = {"status": r.status, "step": r.step_no, "resumes": r.resumes, "cursor": r.cursor}
    n = _cancel_jobs(session, r, f"Cancelled: the session was restarted by {actor}.")
    r.resumes, r.updated_at = r.resumes + 1, now
    session.flush()
    flow.enqueue_resume(_Enq(session), _info(r), now)
    audit(session, actor, "cm.session.restart", f"session:{r.id}", before, {"status": r.status, "step": r.step_no, "resumes": r.resumes, "jobs_cancelled": n})
    store.log_activity(session, r.chat_id, "session.restarted", {"session": r.id, "by": actor, "cursor": r.cursor})


def _resolve(session, type_: str, chat_id: int, note: str) -> None:
    from app.database.models import CmAlert
    now = store.now_utc()
    for a in session.scalars(select(CmAlert).where(CmAlert.type == type_, CmAlert.chat_id == chat_id, CmAlert.status != "resolved")):
        a.status, a.resolved_at = "resolved", now
        a.notes = (a.notes + "\n" if a.notes else "") + f"{now:%Y-%m-%d %H:%M} {note}"


def cancel_session(session, actor: str, role: str, session_id: int) -> None:
    """Ends it for good. A question that is open is closed and counted (the answers are real); nothing more is said in the group."""
    _need(role, "group.control")
    r = _row(session, session_id)
    if r.status not in R.LIVE_STATUSES:
        raise ValidationFailure(f"A session that is {r.status} cannot be cancelled.")
    now = store.now_utc()
    qid = r.cursor.get("qid") if r.cursor.get("phase") == "wait" else None
    if qid:
        SqlSessionRepo(session).close_question(qid, now, void=False)      # commits, which ends this transaction's lock; re-read below
        r = _row(session, session_id)
    before = {"status": r.status, "cursor": r.cursor}
    r.status, r.pause_reason, r.ended_at, r.updated_at = "cancelled", f"Cancelled by {actor}.", now, now
    n = _cancel_jobs(session, r, f"Cancelled: the session was cancelled by {actor}.")
    audit(session, actor, "cm.session.cancel", f"session:{r.id}", before, {"status": "cancelled", "jobs_cancelled": n})
    store.log_activity(session, r.chat_id, "session.cancelled", {"session": r.id, "by": actor})
    if r.settings.get("lock"):
        store.request_unlock(session, r.chat_id, actor, "the class was cancelled")


def set_session_setting(session, actor: str, role: str, session_id: int, key: str, raw: Any) -> Any:
    """Threshold and loop settings for ONE session, effective from the next decision. The chat's own defaults are on the Groups page."""
    _need(role, "group.control")
    if key not in dict(R.EDITABLE_SESSION_SETTINGS):
        raise ValidationFailure("That setting cannot be changed here.")
    r = _row(session, session_id)
    if r.status not in ("scheduled", "running", "paused"):
        raise ValidationFailure(f"A session that is {r.status} can no longer be changed.")
    check = layers._int_range(15, 720) if key == "time_limit_minutes" else layers.VALIDATORS[key]
    try:
        value = check(raw)
    except ValueError as exc:
        raise ValidationFailure(str(exc)) from None
    before = dict(r.settings)
    r.settings = {**before, key: value}
    r.updated_at = store.now_utc()
    audit(session, actor, "cm.session.setting", f"session:{r.id}:{key}", {"value": before.get(key)}, {"value": value})
    return value


# ================================================================ reading (Sessions pages)
def list_sessions(session, limit: int = 40) -> list[dict]:
    rows = session.execute(select(CmSession, CmChat.title).join(CmChat, CmChat.chat_id == CmSession.chat_id).order_by(CmSession.id.desc()).limit(limit)).all()
    out = []
    for s, title in rows:
        qs = session.execute(select(func.count(), func.coalesce(func.sum(CmQuestion.responders), 0), func.coalesce(func.sum(CmQuestion.correct_count), 0))
                             .where(CmQuestion.session_id == s.id, CmQuestion.status == "closed")).one()
        out.append({"s": s, "chat_title": title, "questions": int(qs[0]), "answers": int(qs[1]), "correct": int(qs[2]), "where": where(s)})
    return out


def where(s: CmSession) -> str:
    """A plain sentence for 'where is it now'."""
    c, plan = s.cursor, s.plan
    if s.status in ("done", "cancelled"):
        return s.status.capitalize() + "."
    if c.get("phase") in ("start",):
        return "Not started yet."
    if c.get("phase") == "end":
        return "Finishing: writing the summary."
    sec, con = c.get("sec", 0), c.get("con", 0)
    try:
        concept = plan["sections"][sec]["concepts"][con]["name"]
    except (IndexError, KeyError):
        return "Between sections."
    label = {"wait": "waiting for answers", "result": "judging the answers", "ask": "about to ask", "teach": "teaching", "reteach": "re-teaching",
             "section": "starting the section", "section_end": "closing the section"}.get(c.get("phase"), c.get("phase", ""))
    return f"Section {sec + 1} of {len(plan['sections'])}, '{concept}': {label} (attempt {c.get('att', 1)})."


def flagged_concepts(session, chat_id: int | None = None) -> list[CmConceptStat]:
    cond = [CmConceptStat.flagged.is_(True)] + ([CmConceptStat.chat_id == chat_id] if chat_id else [])
    return list(session.scalars(select(CmConceptStat).where(*cond).order_by(CmConceptStat.flagged_at.desc())))


def eligible_groups(session) -> list[CmChat]:
    rows = session.execute(select(CmChat, CmGroupSettings).join(CmGroupSettings, CmGroupSettings.chat_id == CmChat.chat_id)
                           .where(CmChat.type.in_(group_rules.GROUP_TYPES), CmChat.status == "active", CmGroupSettings.active.is_(True), CmGroupSettings.ready.is_(True))).all()
    return [c for c, _ in rows]


def get_session(session, session_id: int) -> dict | None:
    s = session.get(CmSession, session_id)
    if s is None:
        return None
    chat = session.get(CmChat, s.chat_id)
    sections = list(session.scalars(select(CmSessionSection).where(CmSessionSection.session_id == s.id).order_by(CmSessionSection.position)))
    questions = list(session.scalars(select(CmQuestion).where(CmQuestion.session_id == s.id).order_by(CmQuestion.section_pos, CmQuestion.concept_pos, CmQuestion.attempt_no)))
    by_concept: dict[str, dict] = {}
    for q in questions:
        c = by_concept.setdefault(q.concept, {"concept": q.concept, "asked": 0, "answers": 0, "correct": 0, "last_rate": None, "last_responders": 0, "loops": 0})
        c["asked"] += 1
        if q.status == "closed":
            c["answers"] += q.responders
            c["correct"] += q.correct_count
            c["last_rate"], c["last_responders"], c["loops"] = R.pct(q.correct_count, q.responders), q.responders, q.attempt_no - 1
    flagged = {c.concept: c for c in flagged_concepts(session, s.chat_id)}
    for name, c in by_concept.items():
        c["flagged"] = R.norm_concept(name) in flagged
    learners = list(session.execute(select(CmLearnerStat, func.count(CmResponse.id), func.coalesce(func.sum(case((CmResponse.is_correct.is_(True), 1), else_=0)), 0))
                                    .join(CmResponse, CmResponse.learner_id == CmLearnerStat.learner_id).join(CmQuestion, CmQuestion.id == CmResponse.question_id)
                                    .where(CmLearnerStat.chat_id == s.chat_id, CmQuestion.session_id == s.id, CmResponse.skipped.is_(False))
                                    .group_by(CmLearnerStat.learner_id, CmLearnerStat.chat_id).order_by(CmLearnerStat.learner_id)).all())
    closed = [{"concept": q.concept, "attempt": q.attempt_no, "text": q.text, "responders": q.responders, "correct": q.correct_count} for q in questions if q.status == "closed"]
    cfg = s.settings
    summary = R.summarise(closed, len({ls.learner_id for ls, _, _ in learners}), [c.label for c in flagged.values() if c.flagged_session_id == s.id],
                          int(cfg["mastery_threshold"]), int(cfg["min_responders"]))
    return {"s": s, "chat": chat, "sections": sections, "questions": questions, "concepts": list(by_concept.values()), "learners": learners, "summary": summary,
            "where": where(s), "warnings": R.plan_warnings(s.plan, int(cfg["max_reteach_loops"])), "counts": R.plan_counts(s.plan),
            "settings": [{"key": k, "label": lbl, "value": cfg.get(k)} for k, lbl in R.EDITABLE_SESSION_SETTINGS],
            "type_label": R.QUESTION_TYPE_LABELS, "remaining": R.remaining_plan(s.plan, s.cursor.get("sec", 0), s.cursor.get("con", 0)) if s.status == "unfinished" else None}


def session_counts(session, now: datetime | None = None) -> dict[str, int]:
    now = now or store.now_utc()

    def n(*cond):
        return session.scalar(select(func.count()).select_from(CmSession).where(*cond)) or 0
    stalled = 0
    for s in session.scalars(select(CmSession).where(CmSession.status == "running")):
        if s.updated_at < now - timedelta(seconds=int(s.settings.get("question_seconds", 60)) + 600):
            stalled += 1
    return {"sessions_total": n(), "sessions_running": n(CmSession.status == "running"), "sessions_paused": n(CmSession.status == "paused"),
            "sessions_unfinished": n(CmSession.status == "unfinished", ~select(CmClassDay.id).where(CmClassDay.session_id == CmSession.id, CmClassDay.closed_at.is_not(None)).exists()),   # Phase 4: a closed-out class has had its carry-over decided "sessions_stalled": stalled,
            "concepts_flagged": session.scalar(select(func.count()).select_from(CmConceptStat).where(CmConceptStat.flagged.is_(True))) or 0}
