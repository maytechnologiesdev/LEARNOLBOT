"""SQL side of Phase 5: the flow's repository (a mixin the class repository inherits), what the bot calls for a learner, the Assignments page
operations and the numbers for the Overview.

Every dashboard operation checks the role (app/cm/roles.py) and writes an audit entry, exactly like class_store.py. Every repository method
ends its transaction, so a worker never sits on an open one while it waits for Telegram.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.administration.audit import audit
from app.cm import assign_flow as flow
from app.cm import assign_rules as AR
from app.cm import group_rules, roles, store
from app.cm import session_rules as R
from app.cm import session_store as ss
from app.cm import settings_layers as layers
from app.cm.group_store import _Enq
from app.core.errors import ValidationFailure
from app.database.models import (CmChat, CmConceptStat, CmGroupSettings, CmLearnerStat, CmLessonPlan, CmQuestion, CmResponse, CmSession)
from app.database.models.cm_assign_models import (CmAssignment, CmAssignmentQuestion, CmAssignmentRequest, CmSubmission, CmSubmissionAnswer)
from app.database.models.cm_class_models import CmClassDay
from app.database.session import sync_session


# ================================================================ row -> view
def _a(r: CmAssignment) -> flow.AssignInfo:
    return flow.AssignInfo(r.id, r.session_id, r.chat_id, r.day, r.question_count, r.status, r.accuracy, dict(r.plan or {}), r.regenerated, r.button_posts,
                           r.button_posted_at, r.closed_at, r.reviewed_at, dict(r.review or {}), tuple(r.weak_concepts or ()), r.used_for_day, r.flag_reason)


def _q(r: CmAssignmentQuestion) -> AR.AQuestion:
    return AR.AQuestion(r.id, r.position, r.concept, r.type, r.text, tuple(r.options or ()), r.correct_answer, r.marking_rule, r.accepted if r.accepted is not None else [],
                        r.explanation, dict(r.wrong_notes or {}), tuple(r.examples or ()), r.source)


def _sub(r: CmSubmission) -> flow.SubInfo:
    return flow.SubInfo(r.id, r.assignment_id, r.learner_id, r.status, r.cursor, r.answered_count, r.correct_count, r.incorrect_count, r.skipped_count, r.result_status,
                        r.stats_recorded_at is not None)


def _qrow(aid: int, pos: int, q: dict) -> CmAssignmentQuestion:
    return CmAssignmentQuestion(assignment_id=aid, position=pos, concept=q["concept"][:80], type=q["type"], text=q["text"], options=list(q.get("options") or []),
                                correct_answer=q["correct"], marking_rule=q["marking_rule"], accepted=q.get("accepted") if q.get("accepted") is not None else [],
                                explanation=q.get("explanation", ""), wrong_notes=dict(q.get("wrong_notes") or {}), examples=list(q.get("examples") or []),
                                source=q.get("source", "practice") if q.get("source") in AR.SOURCES else "practice")


# ================================================================ the flow's repository
class SqlAssignMixin:
    """assign_flow.AssignRepo on a session. Mixed into class_store.SqlClassRepo (so the Phase 4 hooks get it) and SqlAssignRepo (for the bot and the page)."""
    assignments_supported = True

    # ---- reads
    def assign(self, assignment_id):
        r = self.s.get(CmAssignment, assignment_id, populate_existing=True)
        out = _a(r) if r is not None else None
        self.s.commit()
        return out

    def assign_by_session(self, session_id):
        r = self.s.scalar(select(CmAssignment).where(CmAssignment.session_id == session_id))
        out = _a(r) if r is not None else None
        self.s.commit()
        return out

    def assign_questions(self, assignment_id):
        out = [_q(r) for r in self.s.scalars(select(CmAssignmentQuestion).where(CmAssignmentQuestion.assignment_id == assignment_id).order_by(CmAssignmentQuestion.position))]
        self.s.commit()
        return out

    def assign_inputs(self, session_id):
        sess = self.s.get(CmSession, session_id)
        if sess is None:
            self.s.commit()
            return None
        cd = self.s.scalar(select(CmClassDay).where(CmClassDay.session_id == session_id))
        qs = list(self.s.scalars(select(CmQuestion).where(CmQuestion.session_id == session_id)))
        closed = [{"concept": q.concept, "attempt": q.attempt_no, "text": q.text, "responders": q.responders, "correct": q.correct_count} for q in qs if q.status == "closed"]
        asked = frozenset(R.norm_concept(q.text) for q in qs)
        flagged = frozenset(c.concept for c in self.s.scalars(select(CmConceptStat).where(CmConceptStat.chat_id == sess.chat_id, CmConceptStat.flagged.is_(True))))
        practice: list[dict] = []
        for pid in ((cd.lesson_plan_id, cd.carry_plan_id) if cd is not None else ()):
            lp = self.s.get(CmLessonPlan, pid) if pid else None
            practice += list(lp.practice or []) if lp is not None else []
        out = flow.Inputs(sess.title, closed, asked, flagged, list(cd.dropped or []) if cd is not None else [], practice, dict(sess.plan))
        self.s.commit()
        return out

    # ---- creating and changing
    def create_assignment(self, session, count, accuracy, plan, questions, status, now, actor):
        stmt = pg_insert(CmAssignment).values(session_id=session.id, chat_id=session.chat_id, day=session.day, question_count=count, generated_at=now, status=status,
                                              accuracy=accuracy, plan=plan, review={}, weak_concepts=[], created_by=actor[:120], created_at=now, updated_at=now)
        row = self.s.execute(stmt.on_conflict_do_nothing(index_elements=[CmAssignment.session_id]).returning(CmAssignment.id)).first()
        created = row is not None
        aid = row[0] if created else self.s.scalar(select(CmAssignment.id).where(CmAssignment.session_id == session.id))
        if created:
            for pos, q in enumerate(questions):
                self.s.add(_qrow(aid, pos, q))
        self.s.commit()
        return aid, created

    def replace_questions(self, assignment_id, count, accuracy, plan, questions, status, now):
        a = self.s.get(CmAssignment, assignment_id, with_for_update=True)
        self.s.execute(delete(CmAssignmentQuestion).where(CmAssignmentQuestion.assignment_id == assignment_id))
        self.s.flush()
        for pos, q in enumerate(questions):
            self.s.add(_qrow(assignment_id, pos, q))
        a.question_count, a.accuracy, a.plan, a.status, a.updated_at = count, accuracy, plan, status, now
        a.regenerated += 1
        self.s.commit()

    def mark_button_posted(self, assignment_id, now):
        self.s.execute(update(CmAssignment).where(CmAssignment.id == assignment_id).values(button_posted_at=now, updated_at=now))
        self.s.commit()

    # ---- the review
    def open_assignments(self, chat_id, before):
        rows = list(self.s.scalars(select(CmAssignment).where(CmAssignment.chat_id == chat_id, CmAssignment.status == "open", CmAssignment.day < before).order_by(CmAssignment.day, CmAssignment.id)))
        out = [_a(r) for r in rows]
        self.s.commit()
        return out

    def close_assignment(self, assignment_id, now):
        self.s.execute(update(CmAssignment).where(CmAssignment.id == assignment_id, CmAssignment.closed_at.is_(None)).values(closed_at=now, updated_at=now))
        self.s.execute(update(CmSubmission).where(CmSubmission.assignment_id == assignment_id, CmSubmission.status == "in_progress")
                       .values(status="submitted", submitted_at=now, updated_at=now))
        self.s.commit()

    def review_data(self, assignment_id):
        rows = self.s.execute(select(CmSubmission.learner_id, CmSubmissionAnswer.question_id, CmSubmissionAnswer.answer, CmSubmissionAnswer.skipped)
                              .join(CmSubmission, CmSubmission.id == CmSubmissionAnswer.submission_id).where(CmSubmission.assignment_id == assignment_id)).all()
        n_q = self.s.scalar(select(func.count()).select_from(CmAssignmentQuestion).where(CmAssignmentQuestion.assignment_id == assignment_id)) or 0
        tapped = self.s.scalar(select(func.count()).select_from(CmAssignmentRequest).where(CmAssignmentRequest.assignment_id == assignment_id)) or 0
        subs = list(self.s.scalars(select(CmSubmission).where(CmSubmission.assignment_id == assignment_id)))
        finished = sum(1 for s in subs if s.answered_count + s.skipped_count >= n_q and n_q > 0)
        out = {"answers": [(int(l), int(q), a, bool(sk)) for l, q, a, sk in rows], "tapped": int(tapped), "started": len(subs), "finished": finished, "partial": len(subs) - finished}
        self.s.commit()
        return out

    def save_marks(self, assignment_id, marks, now):
        subs = {s.learner_id: s for s in self.s.scalars(select(CmSubmission).where(CmSubmission.assignment_id == assignment_id).with_for_update())}
        for sub in subs.values():
            answers = list(self.s.scalars(select(CmSubmissionAnswer).where(CmSubmissionAnswer.submission_id == sub.id)))
            for ans in answers:
                want = marks.get((sub.learner_id, ans.question_id))
                if want is not None and ans.is_correct != want and not ans.skipped:
                    ans.is_correct = want
            real = [x for x in answers if not x.skipped]
            sub.answered_count, sub.skipped_count = len(real), len(answers) - len(real)
            sub.correct_count = sum(1 for x in real if x.is_correct)
            sub.incorrect_count = sub.answered_count - sub.correct_count
            if sub.status == "submitted":
                sub.status = "reviewed"
            sub.updated_at = now
        self.s.commit()

    def save_review(self, assignment_id, record, weak, now):
        self.s.execute(update(CmAssignment).where(CmAssignment.id == assignment_id).values(review=record, weak_concepts=list(weak), updated_at=now))
        self.s.commit()

    def record_learner_stats(self, assignment_id, results, threshold, now):
        """Add each submission to the learner's statistics ONCE (the stamp), then recompute strengths and areas to improve from everything they have answered."""
        a = self.s.get(CmAssignment, assignment_id)
        subs = list(self.s.scalars(select(CmSubmission).where(CmSubmission.assignment_id == assignment_id, CmSubmission.stats_recorded_at.is_(None),
                                                              CmSubmission.answered_count > 0).with_for_update()))
        ids = []
        for sub in subs:
            stmt = pg_insert(CmLearnerStat).values(learner_id=sub.learner_id, chat_id=a.chat_id, answered=sub.answered_count, correct=sub.correct_count,
                                                   accuracy=0.0, strengths=[], weaknesses=[], updated_at=now)
            self.s.execute(stmt.on_conflict_do_update(index_elements=[CmLearnerStat.learner_id, CmLearnerStat.chat_id],
                                                      set_={"answered": CmLearnerStat.answered + sub.answered_count, "correct": CmLearnerStat.correct + sub.correct_count, "updated_at": now}))
            sub.stats_recorded_at = now
            ids.append(sub.learner_id)
        self.s.flush()
        if ids:
            class_per = _class_tallies(self.s, a.chat_id, ids)
            per_assign = assignment_tallies(self.s, a.chat_id, ids)
            for ls in self.s.scalars(select(CmLearnerStat).where(CmLearnerStat.chat_id == a.chat_id, CmLearnerStat.learner_id.in_(ids)).with_for_update()):
                merged: dict[str, tuple[int, int]] = {}
                for src in (class_per.get(ls.learner_id, {}), per_assign.get(ls.learner_id, {})):
                    for concept, (n, ok) in src.items():
                        old = merged.get(concept, (0, 0))
                        merged[concept] = (old[0] + n, old[1] + ok)
                ls.strengths, ls.weaknesses = R.strengths_weaknesses(merged, threshold)
                ls.accuracy = round(ls.correct * 100 / ls.answered, 1) if ls.answered else 0.0
        self.s.commit()
        return len(ids)

    def mark_reviewed(self, assignment_id, now):
        self.s.execute(update(CmAssignment).where(CmAssignment.id == assignment_id, CmAssignment.status == "open").values(status="reviewed", reviewed_at=now, updated_at=now))
        self.s.commit()

    def weak_for_day(self, chat_id, day):
        rows = list(self.s.scalars(select(CmAssignment).where(CmAssignment.chat_id == chat_id, CmAssignment.status == "reviewed", CmAssignment.day < day,
                                                              (CmAssignment.used_for_day.is_(None)) | (CmAssignment.used_for_day == day)).order_by(CmAssignment.day.desc())
                                   .with_for_update()))
        out: list[str] = []
        for r in rows:
            out += [str(w) for w in (r.weak_concepts or [])]
            r.used_for_day = day
        self.s.commit()
        return list(dict.fromkeys(out))[:20]

    def pending_results(self, assignment_id):
        ids = list(self.s.scalars(select(CmSubmission.id).where(CmSubmission.assignment_id == assignment_id, CmSubmission.result_status == "",
                                                                (CmSubmission.answered_count + CmSubmission.skipped_count) > 0).order_by(CmSubmission.id)))
        self.s.commit()
        return [int(i) for i in ids]

    def claim_result(self, submission_id):
        sub = self.s.get(CmSubmission, submission_id, with_for_update=True, populate_existing=True)
        if sub is None or sub.result_status != "" or sub.status not in ("submitted", "reviewed"):
            self.s.commit()
            return None
        sub.result_status, sub.updated_at = "sending", store.now_utc()
        qs = [_q(r) for r in self.s.scalars(select(CmAssignmentQuestion).where(CmAssignmentQuestion.assignment_id == sub.assignment_id).order_by(CmAssignmentQuestion.position))]
        rows = [(sub.learner_id, x.question_id, x.answer, x.skipped) for x in self.s.scalars(select(CmSubmissionAnswer).where(CmSubmissionAnswer.submission_id == sub.id))]
        rv = AR.analyse(qs, rows, threshold=60, min_responders=1)
        me = rv.learners.get(sub.learner_id)
        if me is None:
            sub.result_status = "sent"                                        # nothing was answered: there is no result to send
            self.s.commit()
            return None
        out = (_sub(sub), {"me": me, "answers": {q: a for _l, q, a, sk in rows if not sk}})
        self.s.commit()
        return out

    def mark_result(self, submission_id, status, now, error=""):
        vals: dict[str, Any] = {"result_status": status, "updated_at": now}
        if status == "sent":
            vals["result_sent_at"] = now
        self.s.execute(update(CmSubmission).where(CmSubmission.id == submission_id).values(**vals))
        self.s.commit()

    # ---- the learner's side
    def request(self, assignment_id, learner_id, username, now):
        stmt = pg_insert(CmAssignmentRequest).values(assignment_id=assignment_id, learner_id=learner_id, username_snapshot=(username or "")[:64] or None, requested_at=now)
        new = self.s.execute(stmt.on_conflict_do_update(index_elements=[CmAssignmentRequest.assignment_id, CmAssignmentRequest.learner_id],
                                                        set_={"username_snapshot": (username or "")[:64] or None}).returning(CmAssignmentRequest.requested_at)).first()
        self.s.commit()
        return new is not None and new[0] == now

    def mark_delivered(self, assignment_id, learner_id, now, error=""):
        vals: dict[str, Any] = {"attempts": CmAssignmentRequest.attempts + 1, "last_error": error[:300]}
        if not error:
            vals["delivered_at"] = func.coalesce(CmAssignmentRequest.delivered_at, now)
        self.s.execute(update(CmAssignmentRequest).where(CmAssignmentRequest.assignment_id == assignment_id, CmAssignmentRequest.learner_id == learner_id).values(**vals))
        self.s.commit()

    def submission(self, assignment_id, learner_id, create, now):
        r = self.s.scalar(select(CmSubmission).where(CmSubmission.assignment_id == assignment_id, CmSubmission.learner_id == learner_id))
        if r is None and create:
            self.s.execute(pg_insert(CmSubmission).values(assignment_id=assignment_id, learner_id=learner_id, started_at=now, updated_at=now)
                           .on_conflict_do_nothing(index_elements=[CmSubmission.assignment_id, CmSubmission.learner_id]))
            r = self.s.scalar(select(CmSubmission).where(CmSubmission.assignment_id == assignment_id, CmSubmission.learner_id == learner_id))
        out = _sub(r) if r is not None else None
        self.s.commit()
        return out

    def question_assignment(self, question_id):
        v = self.s.scalar(select(CmAssignmentQuestion.assignment_id).where(CmAssignmentQuestion.id == question_id))
        self.s.commit()
        return v

    def current_submission(self, learner_id):
        r = self.s.scalar(select(CmSubmission).join(CmAssignment, CmAssignment.id == CmSubmission.assignment_id)
                          .where(CmSubmission.learner_id == learner_id, CmSubmission.status == "in_progress", CmAssignment.status == "open", CmAssignment.closed_at.is_(None))
                          .order_by(CmSubmission.started_at.desc()).limit(1))
        out = _sub(r) if r is not None else None
        self.s.commit()
        return out

    def record_answer(self, submission_id, question, answer, correct, skipped, total, now):
        sub = self.s.get(CmSubmission, submission_id, with_for_update=True, populate_existing=True)
        if sub is None or sub.status != "in_progress" or sub.cursor != question.position:
            self.s.rollback()
            return None
        if self.s.get(CmSubmissionAnswer, (submission_id, question.id)) is not None:
            self.s.rollback()
            return None
        self.s.add(CmSubmissionAnswer(submission_id=submission_id, question_id=question.id, answer=None if skipped else answer, is_correct=bool(correct) and not skipped,
                                      skipped=skipped, answered_at=now))
        sub.cursor = question.position + 1
        if skipped:
            sub.skipped_count += 1
        else:
            sub.answered_count += 1
            sub.correct_count += 1 if correct else 0
            sub.incorrect_count += 0 if correct else 1
        if sub.cursor >= total:
            sub.status, sub.submitted_at = "submitted", now
        sub.updated_at = now
        self.s.flush()
        out = _sub(sub)
        self.s.commit()
        return out


def _class_tallies(session, chat_id: int, ids: list[int]) -> dict[int, dict[str, tuple[int, int]]]:
    rows = session.execute(select(CmResponse.learner_id, CmQuestion.concept, func.count(), func.sum(case((CmResponse.is_correct.is_(True), 1), else_=0)))
                           .join(CmQuestion, CmQuestion.id == CmResponse.question_id).join(CmSession, CmSession.id == CmQuestion.session_id)
                           .where(CmSession.chat_id == chat_id, CmResponse.learner_id.in_(ids), CmResponse.skipped.is_(False), CmQuestion.status == "closed")
                           .group_by(CmResponse.learner_id, CmQuestion.concept)).all()
    out: dict[int, dict[str, tuple[int, int]]] = {}
    for lid, concept, n, ok in rows:
        out.setdefault(int(lid), {})[concept] = (int(n), int(ok or 0))
    return out


def assignment_tallies(session, chat_id: int, ids: list[int]) -> dict[int, dict[str, tuple[int, int]]]:
    """Per learner, per concept: (answers, correct) from take-away assignments. The Phase 3 statistics add these, so a learner's strengths and areas
    to improve come from the class and the homework together."""
    if not ids:
        return {}
    rows = session.execute(select(CmSubmission.learner_id, CmAssignmentQuestion.concept, func.count(), func.sum(case((CmSubmissionAnswer.is_correct.is_(True), 1), else_=0)))
                           .join(CmSubmission, CmSubmission.id == CmSubmissionAnswer.submission_id).join(CmAssignmentQuestion, CmAssignmentQuestion.id == CmSubmissionAnswer.question_id)
                           .join(CmAssignment, CmAssignment.id == CmSubmission.assignment_id)
                           .where(CmAssignment.chat_id == chat_id, CmSubmission.learner_id.in_(ids), CmSubmissionAnswer.skipped.is_(False), CmSubmission.stats_recorded_at.is_not(None))
                           .group_by(CmSubmission.learner_id, CmAssignmentQuestion.concept)).all()
    out: dict[int, dict[str, tuple[int, int]]] = {}
    for lid, concept, n, ok in rows:
        out.setdefault(int(lid), {})[concept] = (int(n), int(ok or 0))
    from app.cm.test_store import test_tallies                                  # Phase 7: mock tests and examinations count toward strengths and areas to improve too

    for lid, per in test_tallies(session, chat_id, ids).items():
        for concept, (n, ok) in per.items():
            old = out.setdefault(lid, {}).get(concept, (0, 0))
            out[lid][concept] = (old[0] + n, old[1] + ok)
    return out


class SqlAssignRepo(SqlAssignMixin, ss.SqlSessionRepo):
    """The assignment repository without the daily class: for the bot (a learner's taps and answers) and for the Assignments page."""


@contextmanager
def repo_session():
    with sync_session() as s:
        yield SqlAssignRepo(s)


# ================================================================ what the bot calls (synchronous: the bot runs these in a thread)
def peek_chat_id(assignment_id: int) -> int | None:
    """The group the assignment belongs to, so the bot can check the learner is a member before anything is stored."""
    with repo_session() as repo:
        a = repo.assign(assignment_id)
        return a.chat_id if a is not None else None


def tap_sync(assignment_id: int, learner_id: int, username: str | None, member: bool | None) -> flow.Out:
    with repo_session() as repo:
        return flow.tap(repo, assignment_id, learner_id, username, store.now_utc(), member)


def answer_sync(learner_id: int, *, question_id: int | None = None, option_index: int | None = None, text: str | None = None, skip: bool = False) -> flow.Out:
    with repo_session() as repo:
        return flow.answer(repo, learner_id, store.now_utc(), question_id=question_id, option_index=option_index, text=text, skip=skip)


def awaiting_sync(learner_id: int) -> bool:
    with repo_session() as repo:
        return repo.current_submission(learner_id) is not None


def delivery_sync(assignment_id: int, learner_id: int, error: str = "") -> None:
    with repo_session() as repo:
        repo.mark_delivered(assignment_id, learner_id, store.now_utc(), error)


# ================================================================ dashboard operations
def _need(role: str, capability: str) -> None:
    roles.require(role, capability)


def _group(session, chat_id: int):
    chat = session.get(CmChat, chat_id)
    gs = session.get(CmGroupSettings, chat_id)
    if chat is None or gs is None or chat.type not in group_rules.GROUP_TYPES:
        raise ValidationFailure("That group is not registered.")
    return chat, gs


def _assignment(session, aid: int, lock: bool = False) -> CmAssignment:
    a = session.get(CmAssignment, aid, with_for_update=lock)
    if a is None:
        raise ValidationFailure("That assignment does not exist.")
    return a


def _touched(session, aid: int) -> bool:
    """Has any learner tapped for it? Once someone has, its questions are what they saw and what is marked, so they cannot change."""
    return bool(session.scalar(select(func.count()).select_from(CmAssignmentRequest).where(CmAssignmentRequest.assignment_id == aid)))


def _snap(a: CmAssignment) -> dict:
    return {"status": a.status, "question_count": a.question_count, "chosen": int((a.plan or {}).get("chosen", 0)), "regenerated": a.regenerated}


def create_now(session, actor: str, role: str, chat_id: int, session_id: int) -> str:
    """Queue the take-away for a class that has none (the automatic step was off, or failed). It still never makes a second one for the same class."""
    _need(role, "assignment.run")
    _group(session, chat_id)
    cs = session.get(CmSession, session_id)
    if cs is None or cs.chat_id != chat_id or cs.kind != "class" or cs.status not in ("done", "unfinished"):
        raise ValidationFailure("Only a class that finished (or ran out of time) has a take-away.")
    if session.scalar(select(CmAssignment.id).where(CmAssignment.session_id == session_id)) is not None:
        raise ValidationFailure("That class already has an assignment.")
    key = flow.queue_create(_Enq(session).enqueue, chat_id, cs.day, session_id, store.now_utc(), actor)
    audit(session, actor, "cm.assignment.create_now", f"session:{session_id}", None, {"job": key})
    return key


def regenerate(session, actor: str, role: str, assignment_id: int) -> int:
    """Build the questions again from the class's results and the lesson's practice bank. Not once a learner has tapped."""
    _need(role, "assignment.manage")
    a = _assignment(session, assignment_id, lock=True)
    if a.status not in ("draft", "open") or _touched(session, a.id):
        raise ValidationFailure("Someone has already opened this assignment, so its questions can no longer change. Cancel it and make a new one if it must change.")
    repo = SqlAssignRepo(session)
    inp = repo.assign_inputs(a.session_id)
    if inp is None:
        raise ValidationFailure("The class this assignment follows no longer exists.")
    cfg = store.effective(session, a.chat_id, store.now_utc())
    chosen, info, count, acc = flow.build(inp, cfg, f"{a.chat_id}:{a.day}:{a.session_id}:{a.regenerated + 1}")
    before = _snap(a)
    status = "open" if chosen else "draft"
    repo.replace_questions(a.id, count, acc, info, chosen, status, store.now_utc())
    session.refresh(a)
    _post_if_needed(session, a)
    audit(session, actor, "cm.assignment.regenerate", f"assignment:{a.id}", before, _snap(a))
    return len(chosen)


def edit_questions(session, actor: str, role: str, assignment_id: int, raw: Any) -> int:
    """Replace the questions with an admin's own (a JSON list, checked before saving). Not once a learner has tapped."""
    _need(role, "assignment.manage")
    a = _assignment(session, assignment_id, lock=True)
    if a.status not in ("draft", "open") or _touched(session, a.id):
        raise ValidationFailure("Someone has already opened this assignment, so its questions can no longer change.")
    try:
        qs = AR.validate_set(raw)
    except ValueError as exc:
        raise ValidationFailure(str(exc)) from None
    before = _snap(a)
    plan = dict(a.plan or {})
    plan.update({"chosen": len(qs), "shortfall": max(0, a.question_count - len(qs)), "edited_by": actor[:120], "concepts": [
        {"concept": c, "weight": 0, "rate": None, "answers": 0, "why": ["written by an admin"], "questions": sum(1 for q in qs if q["concept"] == c), "available": 0}
        for c in dict.fromkeys(q["concept"] for q in qs)]})
    repo = SqlAssignRepo(session)
    repo.replace_questions(a.id, a.question_count, a.accuracy, plan, [{**q, "source": "manual"} for q in qs], "open", store.now_utc())
    session.refresh(a)
    _post_if_needed(session, a)
    audit(session, actor, "cm.assignment.edit", f"assignment:{a.id}", before, _snap(a))
    return len(qs)


def _post_if_needed(session, a: CmAssignment) -> None:
    """An assignment that has questions but no button yet (it was a draft) gets its button through the same job as a new one."""
    if a.status == "open" and a.button_posted_at is None:
        flow.queue_create(_Enq(session).enqueue, a.chat_id, a.day, a.session_id, store.now_utc(), "admin")


def post_button_again(session, actor: str, role: str, assignment_id: int) -> None:
    _need(role, "assignment.run")
    a = _assignment(session, assignment_id, lock=True)
    if a.status != "open" or a.closed_at is not None:
        raise ValidationFailure("Only an open assignment has a button.")
    a.button_posts += 1
    a.button_posted_at = None
    session.flush()
    flow.queue_create(_Enq(session).enqueue, a.chat_id, a.day, a.session_id, store.now_utc(), actor)
    audit(session, actor, "cm.assignment.repost_button", f"assignment:{a.id}", None, {"post": a.button_posts})


def run_review_now(session, actor: str, role: str, assignment_id: int) -> str:
    """Queue the review of this assignment now. The worker closes it, marks it, posts the group review and queues the private results."""
    _need(role, "assignment.run")
    a = _assignment(session, assignment_id)
    if a.status != "open":
        raise ValidationFailure("Only an open assignment can be reviewed.")
    now = store.now_utc()
    key = f"{a.chat_id}:{a.day.isoformat()}:asg{a.id}.review.m{int(now.timestamp())}"
    _Enq(session).enqueue(key, flow.KIND_REVIEW, {"assignment_id": a.id, "actor": actor}, a.chat_id, now)
    audit(session, actor, "cm.assignment.review_now", f"assignment:{a.id}", None, {"job": key})
    return key


def cancel(session, actor: str, role: str, assignment_id: int) -> None:
    _need(role, "assignment.run")
    a = _assignment(session, assignment_id, lock=True)
    if a.status == "reviewed":
        raise ValidationFailure("A reviewed assignment cannot be cancelled.")
    before = _snap(a)
    a.status, a.updated_at = "cancelled", store.now_utc()
    audit(session, actor, "cm.assignment.cancel", f"assignment:{a.id}", before, _snap(a))


def set_paused(session, actor: str, role: str, chat_id: int, paused: bool) -> None:
    from app.cm import group_store

    group_store.set_group_setting(session, actor, role, chat_id, "assignment.paused", paused)


def set_table(session, actor: str, role: str, chat_id: int, raw: Any) -> None:
    from app.cm import group_store

    group_store.set_group_setting(session, actor, role, chat_id, "assignment_table", raw)


# ================================================================ reading, for the pages and the Overview
def _today(chat: CmChat, now: datetime) -> date:
    return layers.local_now(chat.timezone, now).date() if layers.valid_timezone(chat.timezone) else now.date()


def overview(session, now: datetime | None = None) -> list[dict]:
    """One entry per group: the size table, the pause switch, recent assignments with participation, and classes that finished with no assignment."""
    now = now or store.now_utc()
    out = []
    for chat, gs in session.execute(select(CmChat, CmGroupSettings).join(CmGroupSettings, CmGroupSettings.chat_id == CmChat.chat_id)
                                    .where(CmChat.type.in_(group_rules.GROUP_TYPES), CmChat.status != "removed").order_by(CmChat.chat_id.desc())).all():
        cfg = store.effective(session, chat.chat_id, now)
        rows = list(session.scalars(select(CmAssignment).where(CmAssignment.chat_id == chat.chat_id).order_by(CmAssignment.id.desc()).limit(10)))
        items = []
        for a in rows:
            tapped = session.scalar(select(func.count()).select_from(CmAssignmentRequest).where(CmAssignmentRequest.assignment_id == a.id)) or 0
            subs = list(session.scalars(select(CmSubmission).where(CmSubmission.assignment_id == a.id)))
            items.append({"a": a, "tapped": tapped, "started": len(subs), "submitted": sum(1 for x in subs if x.status != "in_progress"),
                          "undelivered": session.scalar(select(func.count()).select_from(CmAssignmentRequest).where(CmAssignmentRequest.assignment_id == a.id,
                                                                                                                     CmAssignmentRequest.delivered_at.is_(None))) or 0,
                          "chosen": int((a.plan or {}).get("chosen", 0))})
        have = {a.session_id for a in rows}
        missing = [c for c in session.scalars(select(CmClassDay).where(CmClassDay.chat_id == chat.chat_id, CmClassDay.closed_at.is_not(None), CmClassDay.outcome.in_(("done", "unfinished")),
                                                                       CmClassDay.day >= _today(chat, now) - timedelta(days=7)).order_by(CmClassDay.day.desc()))
                   if c.session_id and c.session_id not in have and session.scalar(select(CmAssignment.id).where(CmAssignment.session_id == c.session_id)) is None]
        out.append({"chat": chat, "gs": gs, "cfg": cfg, "items": items, "missing": missing, "paused": bool(cfg.get("paused") or cfg.get("assignment.paused")),
                    "table": cfg.get("assignment_table") or AR.DEFAULT_TABLE, "tz_ok": layers.valid_timezone(chat.timezone)})
    return out


def detail(session, assignment_id: int) -> dict | None:
    a = session.get(CmAssignment, assignment_id)
    if a is None:
        return None
    import json

    qs = list(session.scalars(select(CmAssignmentQuestion).where(CmAssignmentQuestion.assignment_id == a.id).order_by(CmAssignmentQuestion.position)))
    reqs = list(session.scalars(select(CmAssignmentRequest).where(CmAssignmentRequest.assignment_id == a.id).order_by(CmAssignmentRequest.requested_at)))
    subs = {s.learner_id: s for s in session.scalars(select(CmSubmission).where(CmSubmission.assignment_id == a.id))}
    editable = [{k: v for k, v in {"concept": q.concept, "type": q.type, "text": q.text, "options": list(q.options or []), "correct": q.correct_answer,
                                   "marking_rule": q.marking_rule if not q.options else None,
                                   **({"keywords": q.accepted} if q.marking_rule == "keywords" else {"accepted": list(q.accepted or [])} if q.marking_rule in ("exact", "accepted") else {}),
                                   "explanation": q.explanation, "wrong_notes": dict(q.wrong_notes or {}), "examples": list(q.examples or [])}.items() if v not in (None, [], {}, "")} for q in qs]
    chat = session.get(CmChat, a.chat_id)
    return {"a": a, "chat": chat, "questions": qs, "requests": reqs, "subs": subs, "touched": bool(reqs), "json": json.dumps(editable, indent=2, ensure_ascii=False),
            "session": session.get(CmSession, a.session_id), "rule_labels": AR.RULE_LABELS, "type_labels": AR.TYPE_LABELS}


def assign_counts(session, now: datetime | None = None) -> dict[str, int]:
    """Numbers for the Overview health tile (merged into store.counts()). Empty until the first assignment exists."""
    now = now or store.now_utc()

    def n(stmt):
        return session.scalar(stmt) or 0
    total = n(select(func.count()).select_from(CmAssignment))
    if not total:
        return {}
    a_open = (CmAssignment.status == "open") & CmAssignment.closed_at.is_(None)
    return {"assign_total": total,
            "assign_open": n(select(func.count()).select_from(CmAssignment).where(a_open)),
            "assign_overdue": n(select(func.count()).select_from(CmAssignment).where(a_open, CmAssignment.generated_at < now - timedelta(hours=36))),
            "assign_draft": n(select(func.count()).select_from(CmAssignment).where(CmAssignment.status == "draft", CmAssignment.generated_at > now - timedelta(days=7))),
            "assign_undelivered": n(select(func.count()).select_from(CmAssignmentRequest).where(CmAssignmentRequest.delivered_at.is_(None), CmAssignmentRequest.requested_at < now - timedelta(minutes=10),
                                                                                              CmAssignmentRequest.requested_at > now - timedelta(days=3))),
            "assign_results_stuck": n(select(func.count()).select_from(CmSubmission).where(CmSubmission.result_status == "sending", CmSubmission.updated_at < now - timedelta(minutes=30))),
            "assign_results_unconfirmed": n(select(func.count()).select_from(CmSubmission).where(CmSubmission.result_status == "unconfirmed", CmSubmission.updated_at > now - timedelta(days=7))),
            "assign_missing": n(select(func.count()).select_from(CmClassDay).where(CmClassDay.closed_at.is_not(None), CmClassDay.outcome.in_(("done", "unfinished")),
                                                                                  CmClassDay.day >= (now - timedelta(days=3)).date(), CmClassDay.session_id.is_not(None),
                                                                                  ~select(CmAssignment.id).where(CmAssignment.session_id == CmClassDay.session_id).exists()))}
