"""SQL side of Phase 7: the flow's repository (a mixin the class repository inherits), what the bot calls for a learner, the Tests page operations and the numbers
for the Overview.

Every dashboard operation checks the role (app/cm/roles.py) and writes an audit entry, exactly like assign_store.py. Every repository method ends its transaction, so a
worker never sits on an open one while it waits for Telegram.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import case, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.administration.audit import audit
from app.cm import group_rules, roles, store
from app.cm import session_rules as R
from app.cm import session_store as ss
from app.cm import settings_layers as layers
from app.cm import test_flow as flow
from app.cm.session_flow import PieceInfo
from app.cm import test_rules as T
from app.cm.channel_rules import local_today, post_instant
from app.cm.group_store import _Enq
from app.core.errors import ValidationFailure
from app.database.models import CmChat, CmConceptStat, CmGroupSettings, CmLearnerStat, CmLessonPlan, CmQuestion, CmSession
from app.database.models.cm_channel_models import CmPreflightResult
from app.database.models.cm_class_models import CmClassDay
from app.database.models.cm_test_models import CmTest, CmTestAnswer, CmTestAttempt, CmTestMessage, CmTestQuestion, CmTestRequest
from app.database.session import sync_session

TEST_SETTING_KEYS = ("schedule.group.mock_test_weekday", "schedule.group.mock_test_time", "schedule.group.exam_every_weeks", "schedule.group.exam_time", "exam.first_date",
                     "mock.enabled", "mock.question_count", "mock.duration_minutes", "mock.pass_mark", "mock.window_hours", "mock.instant_score", "mock.grace_seconds",
                     "exam.enabled", "exam.question_count", "exam.duration_minutes", "exam.pass_mark", "exam.window_hours", "exam.instant_score", "exam.grace_seconds",
                     "exam.replaces_mock", "test.auto_release", "test.lookback_days", "test.leaderboard", "test.leaderboard_size", "test.start_catchup_minutes")
SETTING_LABELS = {
    "schedule.group.mock_test_weekday": "Mock test day", "schedule.group.mock_test_time": "Mock test time (HH:MM, empty = no mock test)",
    "schedule.group.exam_every_weeks": "Examination every (weeks)", "schedule.group.exam_time": "Examination time (empty = the mock test's time)",
    "exam.first_date": "First examination (YYYY-MM-DD, empty = no examination)", "mock.enabled": "Mock tests on", "mock.question_count": "Mock test questions",
    "mock.duration_minutes": "Mock test timer (minutes)", "mock.pass_mark": "Mock test pass mark (%)", "mock.window_hours": "Mock test window (hours after it opens)",
    "mock.instant_score": "Mock test: show the score at once", "mock.grace_seconds": "Mock test: grace after the timer (seconds)", "exam.enabled": "Examinations on",
    "exam.question_count": "Examination questions (40 to 60)", "exam.duration_minutes": "Examination timer (minutes)", "exam.pass_mark": "Examination pass mark (%)",
    "exam.window_hours": "Examination window (hours after it opens)", "exam.instant_score": "Examination: show the score at once",
    "exam.grace_seconds": "Examination: grace after the timer (seconds)", "exam.replaces_mock": "No mock test on an examination day", "test.auto_release": "Release results when the window closes",
    "test.lookback_days": "Mock test covers the last (days)", "test.leaderboard": "Leaderboard (names, ranks or off)", "test.leaderboard_size": "Leaderboard size",
    "test.start_catchup_minutes": "Opening post late by more than (minutes) raises an alert"}


# ================================================================ row -> view
def _t(r: CmTest) -> flow.TestInfo:
    return flow.TestInfo(r.id, r.kind, r.chat_id, r.scheduled_for, r.duration_minutes, r.pass_mark, r.status, r.window_closes_at, r.local_date, r.revision, r.question_count, r.origin,
                         r.allow_retake, tuple(int(x) for x in (r.retake_learners or ())), dict(r.plan or {}), dict(r.results or {}), tuple(r.weak_concepts or ()), r.flag_reason,
                         r.opened_at, r.closed_at, r.released_at)


def _a(r: CmTestAttempt) -> flow.AttemptInfo:
    return flow.AttemptInfo(r.id, r.test_id, r.learner_id, r.attempt_no, r.username_snapshot, r.started_at, r.deadline_at, r.status, r.cursor, r.answered_count, r.correct_count,
                            r.skipped_count, r.score, r.passed, r.seconds_taken, r.submitted_at, r.notice_status, r.result_status, r.stats_recorded_at is not None)


def _q(r: CmTestQuestion) -> T.TQuestion:
    return T.TQuestion(r.id, r.position, r.concept, r.type, r.text, tuple(r.options or ()), r.correct_answer, r.marking_rule, r.accepted if r.accepted is not None else [],
                       r.explanation, dict(r.wrong_notes or {}), tuple(r.examples or ()), r.source, r.section, r.week)


def _qrow(tid: int, pos: int, q: dict) -> CmTestQuestion:
    return CmTestQuestion(test_id=tid, position=pos, section=(q.get("section") or T.SECTION_DEFAULT["mock"])[:80], concept=q["concept"][:80], type=q["type"], text=q["text"],
                          options=list(q.get("options") or []), correct_answer=q["correct"], marking_rule=q["marking_rule"],
                          accepted=q.get("accepted") if q.get("accepted") is not None else [], explanation=q.get("explanation", ""), wrong_notes=dict(q.get("wrong_notes") or {}),
                          examples=list(q.get("examples") or []), source=q.get("source", "practice") if q.get("source") in ("practice", "lesson", "class", "manual") else "practice",
                          week=q.get("week"))


# ================================================================ the flow's repository
class SqlTestMixin:
    """test_flow's repository on a session. Mixed into class_store.SqlClassRepo (so the worker's handlers and Phase 4's review hook get it) and SqlTestRepo (the bot and the page)."""
    tests_supported = True

    # ---- reads
    def test(self, test_id):
        r = self.s.get(CmTest, test_id, populate_existing=True)
        out = _t(r) if r is not None else None
        self.s.commit()
        return out

    def test_on(self, chat_id, kind, day, any_status=False):
        q = select(CmTest).where(CmTest.chat_id == chat_id, CmTest.kind == kind, CmTest.local_date == day)
        if not any_status:
            q = q.where(CmTest.status != "cancelled")
        r = self.s.scalar(q.order_by((CmTest.status == "cancelled").asc(), CmTest.id.desc()).limit(1))      # a live test is preferred to a cancelled one
        out = _t(r) if r is not None else None
        self.s.commit()
        return out

    def live_tests(self, chat_id):
        rows = list(self.s.scalars(select(CmTest).where(CmTest.chat_id == chat_id, CmTest.status.in_(T.LIVE_STATUSES)).order_by(CmTest.scheduled_for, CmTest.id)))
        out = [_t(r) for r in rows]
        self.s.commit()
        return out

    def sweepable_tests(self):
        rows = list(self.s.scalars(select(CmTest).where(CmTest.status.in_(T.LIVE_STATUSES)).order_by(CmTest.scheduled_for, CmTest.id)))
        out = [_t(r) for r in rows]
        self.s.commit()
        return out

    def chat_timezone(self, chat_id):
        v = self.s.scalar(select(CmChat.timezone).where(CmChat.chat_id == chat_id))
        self.s.commit()
        return v or "UTC"

    def test_questions(self, test_id):
        out = [_q(r) for r in self.s.scalars(select(CmTestQuestion).where(CmTestQuestion.test_id == test_id).order_by(CmTestQuestion.position))]
        self.s.commit()
        return out

    def class_stats(self, chat_id):
        out = {c.concept: (int(c.attempts), int(c.correct)) for c in self.s.scalars(select(CmConceptStat).where(CmConceptStat.chat_id == chat_id))}
        self.s.commit()
        return out

    def sources(self, chat_id, since, until):
        """The lessons taught in the cycle (classes and sound lessons that ended as done or unfinished), with their plans, practice banks and the questions already asked."""
        sessions = list(self.s.scalars(select(CmSession).where(CmSession.chat_id == chat_id, CmSession.kind.in_(("class", "sound")), CmSession.status.in_(("done", "unfinished")),
                                                                CmSession.day >= since, CmSession.day <= until).order_by(CmSession.day, CmSession.id)))
        out = []
        for sess in sessions:
            asked = frozenset(R.norm_concept(q.text) for q in self.s.scalars(select(CmQuestion).where(CmQuestion.session_id == sess.id)))
            practice: list = []
            cd = self.s.scalar(select(CmClassDay).where(CmClassDay.session_id == sess.id)) if sess.kind == "class" else None
            for pid in ((cd.lesson_plan_id, cd.carry_plan_id) if cd is not None else ()):
                lp = self.s.get(CmLessonPlan, pid) if pid else None
                practice += list(lp.practice or []) if lp is not None else []
            out.append(T.Source(sess.id, sess.day, sess.kind, sess.title, dict(sess.plan or {}), tuple(practice), asked))
        self.s.commit()
        return out

    def mock_rates(self, chat_id, since, until):
        rows = self.s.execute(select(CmTestQuestion.concept, func.count(), func.sum(case((CmTestAnswer.is_correct.is_(True), 1), else_=0)))
                              .join(CmTestAnswer, CmTestAnswer.question_id == CmTestQuestion.id).join(CmTest, CmTest.id == CmTestQuestion.test_id)
                              .where(CmTest.chat_id == chat_id, CmTest.kind == "mock", CmTest.status == "released", CmTest.local_date >= since, CmTest.local_date <= until,
                                     CmTestAnswer.skipped.is_(False)).group_by(CmTestQuestion.concept)).all()
        out: dict[str, tuple[int, int]] = {}
        for concept, n, ok in rows:
            k = R.norm_concept(concept)
            a, b = out.get(k, (0, 0))
            out[k] = (a + int(n), b + int(ok or 0))
        self.s.commit()
        return out

    def mock_history(self, chat_id, learner_id, since, until):
        rows = self.s.execute(select(CmTest.local_date, func.max(CmTestAttempt.score)).join(CmTestAttempt, CmTestAttempt.test_id == CmTest.id)
                              .where(CmTest.chat_id == chat_id, CmTest.kind == "mock", CmTest.status == "released", CmTest.local_date >= since, CmTest.local_date <= until,
                                     CmTestAttempt.learner_id == learner_id, CmTestAttempt.status.in_(T.FINAL_ATTEMPT)).group_by(CmTest.local_date).order_by(CmTest.local_date)).all()
        out = [(d, float(s)) for d, s in rows if s is not None]
        self.s.commit()
        return out

    def attempts(self, test_id):
        out = [_a(r) for r in self.s.scalars(select(CmTestAttempt).where(CmTestAttempt.test_id == test_id).order_by(CmTestAttempt.id))]
        self.s.commit()
        return out

    def latest_attempt(self, test_id, learner_id):
        r = self.s.scalar(select(CmTestAttempt).where(CmTestAttempt.test_id == test_id, CmTestAttempt.learner_id == learner_id).order_by(CmTestAttempt.attempt_no.desc()).limit(1))
        out = _a(r) if r is not None else None
        self.s.commit()
        return out

    def attempt_answers(self, attempt_id):
        out = {int(a.question_id): (None if a.skipped else a.answer) for a in self.s.scalars(select(CmTestAnswer).where(CmTestAnswer.attempt_id == attempt_id))}
        self.s.commit()
        return out

    def overdue_attempts(self, now):
        out = [_a(r) for r in self.s.scalars(select(CmTestAttempt).where(CmTestAttempt.status == "in_progress", CmTestAttempt.deadline_at < now).order_by(CmTestAttempt.deadline_at))]
        self.s.commit()
        return out

    def beat(self, name, now):
        """Phase 9: the time this loop last ran (None the first time); records `now`. One statement, so two workers cannot both see the old value."""
        row = self.s.execute(text("WITH old AS (SELECT at FROM cm_beats WHERE name = :n FOR UPDATE) "
                                  "INSERT INTO cm_beats (name, at) VALUES (:n, :t) ON CONFLICT (name) DO UPDATE SET at = EXCLUDED.at "
                                  "RETURNING (SELECT at FROM old)"), {"n": name, "t": now}).first()
        self.s.commit()
        return row[0] if row else None

    def extend_open(self, seconds, since, now):
        """Phase 9: move later by `seconds` every attempt still in progress and every open test window that was alive when the server stopped (`since`)."""
        delta = timedelta(seconds=int(seconds))
        a = self.s.execute(update(CmTestAttempt).where(CmTestAttempt.status == "in_progress", CmTestAttempt.deadline_at > since)
                           .values(deadline_at=CmTestAttempt.deadline_at + delta)).rowcount or 0
        w = self.s.execute(update(CmTest).where(CmTest.status == "open", CmTest.window_closes_at > since)
                           .values(window_closes_at=CmTest.window_closes_at + delta)).rowcount or 0
        self.s.commit()
        return int(a) + int(w)

    def in_progress_count(self, test_id):
        n = self.s.scalar(select(func.count()).select_from(CmTestAttempt).where(CmTestAttempt.test_id == test_id, CmTestAttempt.status == "in_progress")) or 0
        self.s.commit()
        return int(n)

    def request_counts(self, test_id):
        tapped = self.s.scalar(select(func.count()).select_from(CmTestRequest).where(CmTestRequest.test_id == test_id)) or 0
        started = self.s.scalar(select(func.count(func.distinct(CmTestAttempt.learner_id))).where(CmTestAttempt.test_id == test_id)) or 0
        self.s.commit()
        return int(tapped), int(started)

    # ---- creating and changing
    def create_test(self, chat_id, kind, day, p, origin, actor, now):
        stmt = pg_insert(CmTest).values(kind=kind, chat_id=chat_id, scheduled_for=p["scheduled_for"], duration_minutes=p["duration_minutes"], pass_mark=p["pass_mark"],
                                        status="planned", window_closes_at=p["window_closes_at"], local_date=day, question_count=p["question_count"], origin=origin,
                                        retake_learners=[], plan={}, results={}, weak_concepts=[], created_by=actor[:120], created_at=now, updated_at=now)
        row = self.s.execute(stmt.on_conflict_do_nothing(index_elements=[CmTest.chat_id, CmTest.kind, CmTest.local_date], index_where=text("status <> 'cancelled'"))
                             .returning(CmTest.id)).first()
        created = row is not None
        tid = row[0] if created else self.s.scalar(select(CmTest.id).where(CmTest.chat_id == chat_id, CmTest.kind == kind, CmTest.local_date == day, CmTest.status != "cancelled"))
        if created:
            self.log(chat_id, "test.created", {"test": tid, "kind": kind, "origin": origin})
        self.s.commit()
        return tid, created

    def update_schedule(self, test_id, p, now, bump):
        vals: dict[str, Any] = {"scheduled_for": p["scheduled_for"], "duration_minutes": p["duration_minutes"], "pass_mark": p["pass_mark"], "window_closes_at": p["window_closes_at"],
                                "question_count": p["question_count"], "updated_at": now}
        if bump:
            vals["revision"] = CmTest.revision + 1
        self.s.execute(update(CmTest).where(CmTest.id == test_id, CmTest.status.in_(T.EDITABLE_STATUSES)).values(**vals))
        self.s.commit()

    def transition(self, test_id, froms, to, now, **fields):
        n = self.s.execute(update(CmTest).where(CmTest.id == test_id, CmTest.status.in_(tuple(froms))).values(status=to, updated_at=now, **fields)).rowcount or 0
        self.s.commit()
        return n > 0

    def replace_questions(self, test_id, questions, plan, status, reason, now):
        if self.s.scalar(select(func.count()).select_from(CmTestAttempt).where(CmTestAttempt.test_id == test_id)):
            self.s.rollback()
            raise RuntimeError("someone has already started this test, so its questions cannot change")
        t = self.s.get(CmTest, test_id, with_for_update=True)
        self.s.execute(delete(CmTestQuestion).where(CmTestQuestion.test_id == test_id))
        self.s.flush()
        for pos, q in enumerate(questions):
            self.s.add(_qrow(test_id, pos, q))
        plan = {**plan, "chosen": len(questions)}
        t.plan, t.status, t.flag_reason, t.updated_at = plan, status, reason[:1000], now
        self.s.commit()

    def save_results(self, test_id, record, weak, now):
        self.s.execute(update(CmTest).where(CmTest.id == test_id).values(results=record, weak_concepts=list(weak), updated_at=now))
        self.s.commit()

    # ---- the group's outbox
    def test_piece(self, test_id, key, text_, payload):
        self.s.execute(pg_insert(CmTestMessage).values(test_id=test_id, msg_key=key, text=text_, payload=payload, status="pending")
                       .on_conflict_do_nothing(index_elements=[CmTestMessage.test_id, CmTestMessage.msg_key]))
        r = self.s.scalar(select(CmTestMessage).where(CmTestMessage.test_id == test_id, CmTestMessage.msg_key == key))
        out = PieceInfo(r.id, r.msg_key, "text", r.text, dict(r.payload), r.status)
        self.s.commit()
        return out

    def claim_test_piece(self, piece_id):
        n = self.s.execute(update(CmTestMessage).where(CmTestMessage.id == piece_id, CmTestMessage.status == "pending").values(status="sending")).rowcount or 0
        self.s.commit()
        return n > 0

    def mark_test_piece(self, piece_id, status, *, message_id=None, error=""):
        vals: dict[str, Any] = {"status": status, "error": error[:300]}
        if message_id is not None:
            vals["message_id"] = message_id
        if status == "sent":
            vals["sent_at"] = store.now_utc()
        self.s.execute(update(CmTestMessage).where(CmTestMessage.id == piece_id).values(**vals))
        self.s.commit()

    # ---- the learner's side
    def request(self, test_id, learner_id, username, now):
        stmt = pg_insert(CmTestRequest).values(test_id=test_id, learner_id=learner_id, username_snapshot=(username or "")[:64] or None, requested_at=now)
        self.s.execute(stmt.on_conflict_do_update(index_elements=[CmTestRequest.test_id, CmTestRequest.learner_id], set_={"username_snapshot": (username or "")[:64] or None}))
        self.s.commit()

    def mark_delivered(self, test_id, learner_id, now, error=""):
        vals: dict[str, Any] = {"attempts": CmTestRequest.attempts + 1, "last_error": error[:300]}
        if not error:
            vals["delivered_at"] = func.coalesce(CmTestRequest.delivered_at, now)
        self.s.execute(update(CmTestRequest).where(CmTestRequest.test_id == test_id, CmTestRequest.learner_id == learner_id).values(**vals))
        self.s.commit()

    def create_attempt(self, t, learner_id, username, now):
        last = self.s.scalar(select(func.max(CmTestAttempt.attempt_no)).where(CmTestAttempt.test_id == t.id, CmTestAttempt.learner_id == learner_id)) or 0
        stmt = pg_insert(CmTestAttempt).values(test_id=t.id, learner_id=learner_id, attempt_no=last + 1, username_snapshot=(username or "")[:64] or None, started_at=now,
                                               deadline_at=T.deadline(now, t.duration_minutes), section_scores={}, concept_scores={}, updated_at=now)
        row = self.s.execute(stmt.on_conflict_do_nothing(index_elements=[CmTestAttempt.test_id, CmTestAttempt.learner_id, CmTestAttempt.attempt_no]).returning(CmTestAttempt.id)).first()
        out = _a(self.s.get(CmTestAttempt, row[0])) if row is not None else None
        self.s.commit()
        return out

    def question_test(self, question_id):
        v = self.s.scalar(select(CmTestQuestion.test_id).where(CmTestQuestion.id == question_id))
        self.s.commit()
        return v

    def current_attempt(self, learner_id):
        r = self.s.scalar(select(CmTestAttempt).join(CmTest, CmTest.id == CmTestAttempt.test_id)
                          .where(CmTestAttempt.learner_id == learner_id, CmTestAttempt.status == "in_progress", CmTest.status.in_(("open", "closed")))
                          .order_by(CmTestAttempt.started_at.desc()).limit(1))
        out = _a(r) if r is not None else None
        self.s.commit()
        return out

    def record_answer(self, attempt_id, question, answer, correct, skipped, total, now):
        att = self.s.get(CmTestAttempt, attempt_id, with_for_update=True, populate_existing=True)
        if att is None or att.status != "in_progress" or att.cursor != question.position:
            self.s.rollback()
            return None
        if self.s.get(CmTestAnswer, (attempt_id, question.id)) is not None:
            self.s.rollback()
            return None
        self.s.add(CmTestAnswer(attempt_id=attempt_id, question_id=question.id, answer=None if skipped else answer, is_correct=bool(correct) and not skipped, skipped=skipped, answered_at=now))
        att.cursor = question.position + 1
        if skipped:
            att.skipped_count += 1
        else:
            att.answered_count += 1
            att.correct_count += 1 if correct else 0
        att.updated_at = now
        self.s.flush()
        out = _a(att)
        self.s.commit()
        return out

    def finish_attempt(self, attempt_id, status, sc, seconds, now):
        att = self.s.get(CmTestAttempt, attempt_id, with_for_update=True, populate_existing=True)
        if att is None or att.status != "in_progress":
            self.s.rollback()
            return None
        att.status, att.submitted_at, att.score, att.passed, att.seconds_taken = status, now, sc.score, sc.passed, seconds
        att.section_scores, att.concept_scores = sc.sections, sc.concepts
        att.answered_count, att.correct_count, att.skipped_count = sc.answered, sc.correct, sc.skipped
        att.notice_status = "sent" if status == "submitted" else att.notice_status          # a learner who hands in sees the score in the same chat
        att.updated_at = now
        self.s.flush()
        out = _a(att)
        self.s.commit()
        return out

    # ---- release
    def save_scores(self, test_id, scored, now):
        for att in self.s.scalars(select(CmTestAttempt).where(CmTestAttempt.test_id == test_id, CmTestAttempt.id.in_(list(scored) or [0])).with_for_update()):
            sc = scored[att.id]
            att.score, att.passed, att.section_scores, att.concept_scores = sc.score, sc.passed, sc.sections, sc.concepts
            att.answered_count, att.correct_count, att.skipped_count, att.updated_at = sc.answered, sc.correct, sc.skipped, now
            for ans in self.s.scalars(select(CmTestAnswer).where(CmTestAnswer.attempt_id == att.id)):
                want = sc.marks.get(ans.question_id)
                if want is not None and ans.is_correct != want and not ans.skipped:
                    ans.is_correct = want
        self.s.commit()

    def record_learner_stats(self, test_id, results, threshold, now):
        """Add each attempt to the learner's statistics ONCE (the stamp), then recompute strengths and areas to improve from everything they have answered."""
        from app.cm import assign_store as asg

        t = self.s.get(CmTest, test_id)
        ids, rows = [], list(self.s.scalars(select(CmTestAttempt).where(CmTestAttempt.test_id == test_id, CmTestAttempt.stats_recorded_at.is_(None), CmTestAttempt.answered_count > 0,
                                                                        CmTestAttempt.status.in_(T.FINAL_ATTEMPT)).with_for_update()))
        for att in rows:
            stmt = pg_insert(CmLearnerStat).values(learner_id=att.learner_id, chat_id=t.chat_id, answered=att.answered_count, correct=att.correct_count, accuracy=0.0, strengths=[], weaknesses=[], updated_at=now)
            self.s.execute(stmt.on_conflict_do_update(index_elements=[CmLearnerStat.learner_id, CmLearnerStat.chat_id],
                                                      set_={"answered": CmLearnerStat.answered + att.answered_count, "correct": CmLearnerStat.correct + att.correct_count, "updated_at": now}))
            att.stats_recorded_at = now
            ids.append(att.learner_id)
        self.s.flush()
        if ids:
            class_per = asg._class_tallies(self.s, t.chat_id, ids)
            per_assign = asg.assignment_tallies(self.s, t.chat_id, ids)          # includes the tests that were recorded (see assignment_tallies)
            for ls in self.s.scalars(select(CmLearnerStat).where(CmLearnerStat.chat_id == t.chat_id, CmLearnerStat.learner_id.in_(ids)).with_for_update()):
                merged: dict[str, tuple[int, int]] = {}
                for src in (class_per.get(ls.learner_id, {}), per_assign.get(ls.learner_id, {})):
                    for concept, (n, ok) in src.items():
                        old = merged.get(concept, (0, 0))
                        merged[concept] = (old[0] + n, old[1] + ok)
                ls.strengths, ls.weaknesses = R.strengths_weaknesses(merged, threshold)
                ls.accuracy = round(ls.correct * 100 / ls.answered, 1) if ls.answered else 0.0
        self.s.commit()
        return len(ids)

    def pending_results(self, test_id):
        out = list(self.s.scalars(select(CmTestAttempt.id).where(CmTestAttempt.test_id == test_id, CmTestAttempt.result_status == "", CmTestAttempt.status.in_(T.FINAL_ATTEMPT)).order_by(CmTestAttempt.id)))
        self.s.commit()
        return [int(i) for i in out]

    def claim_result(self, attempt_id):
        att = self.s.get(CmTestAttempt, attempt_id, with_for_update=True, populate_existing=True)
        if att is None or att.result_status != "" or att.status not in T.FINAL_ATTEMPT:
            self.s.commit()
            return None
        att.result_status, att.updated_at = "sending", store.now_utc()
        out = _a(att)
        self.s.commit()
        return out

    def mark_result(self, attempt_id, status, now):
        vals: dict[str, Any] = {"result_status": status, "updated_at": now}
        if status == "sent":
            vals["result_sent_at"] = now
        self.s.execute(update(CmTestAttempt).where(CmTestAttempt.id == attempt_id).values(**vals))
        self.s.commit()

    def claim_notice(self, attempt_id):
        n = self.s.execute(update(CmTestAttempt).where(CmTestAttempt.id == attempt_id, CmTestAttempt.notice_status == "", CmTestAttempt.status.in_(T.FINAL_ATTEMPT))
                           .values(notice_status="sending", updated_at=store.now_utc())).rowcount or 0
        att = self.s.get(CmTestAttempt, attempt_id, populate_existing=True) if n else None
        out = _a(att) if att is not None else None
        self.s.commit()
        return out

    def mark_notice(self, attempt_id, status, now):
        self.s.execute(update(CmTestAttempt).where(CmTestAttempt.id == attempt_id).values(notice_status=status, updated_at=now))
        self.s.commit()

    def test_weak_for_day(self, chat_id, day):
        rows = list(self.s.scalars(select(CmTest).where(CmTest.chat_id == chat_id, CmTest.status == "released", CmTest.local_date < day,
                                                        (CmTest.weak_used_for_day.is_(None)) | (CmTest.weak_used_for_day == day)).order_by(CmTest.local_date.desc()).with_for_update()))
        out: list[str] = []
        for r in rows:
            out += [str(w) for w in (r.weak_concepts or [])]
            r.weak_used_for_day = day
        self.s.commit()
        return list(dict.fromkeys(out))[:20]


class SqlTestRepo(SqlTestMixin, ss.SqlSessionRepo):
    """The test repository without the daily class: for the bot (a learner's taps and answers) and for the Tests page."""


@contextmanager
def repo_session():
    with sync_session() as s:
        yield SqlTestRepo(s)


def test_tallies(session, chat_id: int, ids: list[int]) -> dict[int, dict[str, tuple[int, int]]]:
    """Per learner, per concept: (answers, correct) from tests whose attempts were added to the statistics. assign_store.assignment_tallies adds these."""
    if not ids:
        return {}
    rows = session.execute(select(CmTestAttempt.learner_id, CmTestQuestion.concept, func.count(), func.sum(case((CmTestAnswer.is_correct.is_(True), 1), else_=0)))
                           .join(CmTestAttempt, CmTestAttempt.id == CmTestAnswer.attempt_id).join(CmTestQuestion, CmTestQuestion.id == CmTestAnswer.question_id)
                           .join(CmTest, CmTest.id == CmTestAttempt.test_id)
                           .where(CmTest.chat_id == chat_id, CmTestAttempt.learner_id.in_(ids), CmTestAnswer.skipped.is_(False), CmTestAttempt.stats_recorded_at.is_not(None))
                           .group_by(CmTestAttempt.learner_id, CmTestQuestion.concept)).all()
    out: dict[int, dict[str, tuple[int, int]]] = {}
    for lid, concept, n, ok in rows:
        out.setdefault(int(lid), {})[concept] = (int(n), int(ok or 0))
    return out


# ================================================================ what the worker and the bot call (synchronous: each runs in a thread or in the worker)
def plan_tests() -> dict[str, int]:
    from app.cm import class_store

    with class_store.repo_session() as repo:
        return flow.plan(repo, store.now_utc())


def sweep_sync(gw=None) -> dict[str, int]:
    from app.cm import class_store

    with class_store.repo_session() as repo:
        return asyncio.run(flow.sweep(repo, gw, store.now_utc()))


def peek_chat_id(test_id: int) -> int | None:
    with repo_session() as repo:
        t = repo.test(test_id)
        return t.chat_id if t is not None else None


def tap_sync(test_id: int, learner_id: int, username: str | None, member: bool | None) -> flow.Out:
    with repo_session() as repo:
        return asyncio.run(flow.tap(repo, test_id, learner_id, username, store.now_utc(), member))


def answer_sync(learner_id: int, *, question_id: int | None = None, option_index: int | None = None, text_: str | None = None, skip: bool = False) -> flow.Out:
    with repo_session() as repo:
        return asyncio.run(flow.answer(repo, learner_id, store.now_utc(), question_id=question_id, option_index=option_index, text=text_, skip=skip))


def awaiting_sync(learner_id: int) -> bool:
    with repo_session() as repo:
        return repo.current_attempt(learner_id) is not None


def delivery_sync(test_id: int, learner_id: int, error: str = "") -> None:
    with repo_session() as repo:
        repo.mark_delivered(test_id, learner_id, store.now_utc(), error)


# ================================================================ dashboard operations
def _need(role: str, capability: str) -> None:
    roles.require(role, capability)


def _group(session, chat_id: int):
    chat = session.get(CmChat, chat_id)
    gs = session.get(CmGroupSettings, chat_id)
    if chat is None or gs is None or chat.type not in group_rules.GROUP_TYPES:
        raise ValidationFailure("That group is not registered.")
    return chat, gs


def _test(session, tid: int, lock: bool = False) -> CmTest:
    r = session.get(CmTest, tid, with_for_update=lock)
    if r is None:
        raise ValidationFailure("That test does not exist.")
    return r


def _touched(session, tid: int) -> bool:
    """Has anyone tapped or started? Once they have, its questions are what they saw and what is marked, so they cannot change."""
    return bool(session.scalar(select(func.count()).select_from(CmTestRequest).where(CmTestRequest.test_id == tid))
                or session.scalar(select(func.count()).select_from(CmTestAttempt).where(CmTestAttempt.test_id == tid)))


def _snap(t: CmTest) -> dict:
    return {"status": t.status, "scheduled_for": t.scheduled_for.isoformat(), "window_closes_at": t.window_closes_at.isoformat(), "duration": t.duration_minutes,
            "pass_mark": t.pass_mark, "revision": t.revision}


def _announced(session, tid: int) -> bool:
    return bool(session.scalar(select(func.count()).select_from(CmTestMessage).where(CmTestMessage.test_id == tid, CmTestMessage.status.in_(("sent", "unconfirmed")))))


def _repo(session) -> SqlTestRepo:
    return SqlTestRepo(session)


def _parse_when(chat: CmChat, day: str, clock: str, now: datetime) -> tuple[date, datetime]:
    if not layers.valid_timezone(chat.timezone):
        raise ValidationFailure("Set the group's timezone first.")
    try:
        d = date.fromisoformat(day.strip())
        layers.parse_clock(clock)
    except ValueError:
        raise ValidationFailure("Give the date as YYYY-MM-DD and the time as HH:MM.") from None
    start = post_instant(d, clock.strip(), chat.timezone)
    if start <= now:
        raise ValidationFailure("That time has already passed. Choose a time in the future, or use Start now on an existing test.")
    return d, start


def schedule_test(session, actor: str, role: str, chat_id: int, kind: str, day: str, clock: str, duration: str = "", pass_mark: str = "", window_hours: str = "",
                  questions: str = "") -> int:
    """Make a test by hand (an extra mock test, an examination on its own date). It does not follow the settings afterwards."""
    _need(role, "test.manage")
    if kind not in T.KINDS:
        raise ValidationFailure("Choose a mock test or an examination.")
    chat, _gs = _group(session, chat_id)
    now = store.now_utc()
    d, start = _parse_when(chat, day, clock, now)
    cfg = store.effective(session, chat_id, now)

    def num(raw: str, default: int, lo: int, hi: int, what: str) -> int:
        if not str(raw).strip():
            return default
        if not str(raw).strip().isdigit() or not lo <= int(raw) <= hi:
            raise ValidationFailure(f"{what}: enter a whole number from {lo} to {hi}.")
        return int(raw)
    dur = num(duration, int(cfg[f"{kind}.duration_minutes"]), 5, 360, "Timer")
    pm = num(pass_mark, int(cfg[f"{kind}.pass_mark"]), 1, 100, "Pass mark")
    win = num(window_hours, int(cfg[f"{kind}.window_hours"]), 1, 336, "Window")
    p = {"scheduled_for": start, "duration_minutes": dur, "pass_mark": pm, "window_closes_at": start + timedelta(hours=win), "question_count": int(cfg[f"{kind}.question_count"])}
    repo = _repo(session)
    tid, created = repo.create_test(chat_id, kind, d, p, "manual", actor, now)
    if not created:
        raise ValidationFailure(f"A {T.LABELS_LOWER[kind]} is already planned for {d:%d %B %Y}. Reschedule or cancel it first.")
    if questions.strip():
        edit_questions(session, actor, role, tid, _json(questions))
    audit(session, actor, "cm.test.schedule", f"test:{tid}", None, {"kind": kind, "date": d.isoformat(), "time": clock})
    return tid


def _json(raw: str):
    import json

    try:
        return json.loads(raw)
    except ValueError:
        raise ValidationFailure("The questions must be valid JSON.") from None


def update_test(session, actor: str, role: str, test_id: int, duration: str, pass_mark: str) -> None:
    _need(role, "test.manage")
    t = _test(session, test_id, lock=True)
    if t.status not in T.EDITABLE_STATUSES:
        raise ValidationFailure("Only a test that has not opened yet can change its timer or pass mark.")
    before = _snap(t)
    for raw, lo, hi, what in ((duration, 5, 360, "Timer"), (pass_mark, 1, 100, "Pass mark")):
        if not str(raw).strip().isdigit() or not lo <= int(raw) <= hi:
            raise ValidationFailure(f"{what}: enter a whole number from {lo} to {hi}.")
    t.duration_minutes, t.pass_mark, t.origin, t.updated_at = int(duration), int(pass_mark), "manual", store.now_utc()
    audit(session, actor, "cm.test.update", f"test:{t.id}", before, _snap(t))


def reschedule(session, actor: str, role: str, test_id: int, day: str, clock: str) -> None:
    """A new time for a test that has not opened. The old time's jobs do nothing (the revision changes), and if learners were already told, the group is told the new time."""
    _need(role, "test.manage")
    t = _test(session, test_id, lock=True)
    if t.status not in T.EDITABLE_STATUSES:
        raise ValidationFailure("Only a test that has not opened yet can be moved. Use Extend to keep an open test open longer.")
    chat, _gs = _group(session, t.chat_id)
    now = store.now_utc()
    d, start = _parse_when(chat, day, clock, now)
    clash = session.scalar(select(CmTest.id).where(CmTest.chat_id == t.chat_id, CmTest.kind == t.kind, CmTest.local_date == d, CmTest.status != "cancelled", CmTest.id != t.id))
    if clash is not None:
        raise ValidationFailure(f"A {T.LABELS_LOWER[t.kind]} is already planned for {d:%d %B %Y}.")
    before = _snap(t)
    length = t.window_closes_at - t.scheduled_for
    t.scheduled_for, t.window_closes_at, t.local_date, t.revision, t.origin, t.updated_at = start, start + length, d, t.revision + 1, "manual", now
    session.flush()
    if _announced(session, t.id):
        flow.notify_job(_Enq(session), _t(t), "moved", now)
    audit(session, actor, "cm.test.reschedule", f"test:{t.id}", before, _snap(t))


def extend(session, actor: str, role: str, test_id: int, hours: str) -> None:
    """Keep a test open longer. A closed test that has not been released is opened again."""
    _need(role, "test.run")
    t = _test(session, test_id, lock=True)
    if t.status not in ("open", "closed"):
        raise ValidationFailure("Only an open (or just closed) test can be extended.")
    if not str(hours).strip().isdigit() or not 1 <= int(hours) <= 336:
        raise ValidationFailure("Enter the number of hours to add, from 1 to 336.")
    now = store.now_utc()
    before = _snap(t)
    t.window_closes_at = max(t.window_closes_at, now) + timedelta(hours=int(hours))
    if t.status == "closed":
        t.status, t.closed_at = "open", None
    n = int((t.plan or {}).get("extensions", 0)) + 1
    t.plan = {**(t.plan or {}), "extensions": n}
    t.updated_at = now
    session.flush()
    flow.notify_job(_Enq(session), _t(t), "extended", now, {"n": n})
    audit(session, actor, "cm.test.extend", f"test:{t.id}", before, _snap(t))


def cancel(session, actor: str, role: str, test_id: int) -> None:
    _need(role, "test.run")
    t = _test(session, test_id, lock=True)
    if t.status in ("released", "cancelled", "missed"):
        raise ValidationFailure(f"A {t.status} test cannot be cancelled.")
    before = _snap(t)
    announced = _announced(session, t.id)
    t.status, t.updated_at = "cancelled", store.now_utc()
    session.flush()
    if announced:
        flow.notify_job(_Enq(session), _t(t), "cancelled", store.now_utc(), {"announced": True})
    audit(session, actor, "cm.test.cancel", f"test:{t.id}", before, _snap(t))


def edit_questions(session, actor: str, role: str, test_id: int, raw: Any) -> int:
    """Replace the questions with an admin's own (a JSON list, checked before saving). Not once anyone has tapped."""
    _need(role, "test.manage")
    t = _test(session, test_id, lock=True)
    if t.status not in T.EDITABLE_STATUSES or _touched(session, t.id):
        raise ValidationFailure("Someone has already opened this test, so its questions can no longer change. Cancel it and make a new one if it must change.")
    try:
        qs = T.validate_set(raw, t.kind)
    except ValueError as exc:
        raise ValidationFailure(str(exc)) from None
    blocking, warnings = T.set_problems(t.kind, qs, t.question_count)
    before = _snap(t)
    plan = {"kind": t.kind, "edited_by": actor[:120], "requested": t.question_count, "shortfall": max(0, t.question_count - len(qs)),
            "sections": [{"title": s, "questions": sum(1 for q in qs if q["section"] == s)} for s in dict.fromkeys(q["section"] for q in qs)], "warnings": warnings,
            "formats": sorted({q["type"] for q in qs}), "concepts": []}
    _repo(session).replace_questions(t.id, [{**q, "source": "manual"} for q in qs], plan, "draft" if blocking else "ready", " ".join(blocking), store.now_utc())
    session.refresh(t)
    audit(session, actor, "cm.test.edit", f"test:{t.id}", before, {**_snap(t), "questions": len(qs)})
    return len(qs)


def regenerate(session, actor: str, role: str, test_id: int) -> int:
    """Build the questions again from what was taught in the cycle. Not once anyone has tapped."""
    _need(role, "test.manage")
    t = _test(session, test_id, lock=True)
    if t.status not in T.EDITABLE_STATUSES or _touched(session, t.id):
        raise ValidationFailure("Someone has already opened this test, so its questions can no longer change.")
    info = _t(t)
    cfg = store.effective(session, t.chat_id, store.now_utc())
    before = _snap(t)
    n, status = asyncio.run(flow.build_for(_repo(session), info, cfg, store.now_utc(), actor))
    session.refresh(t)
    audit(session, actor, "cm.test.regenerate", f"test:{t.id}", before, {**_snap(t), "questions": n})
    return n


def start_now(session, actor: str, role: str, test_id: int) -> str:
    """Open the test now: it is posted within a minute, whatever the pause switch says. Its window runs from now."""
    _need(role, "test.run")
    t = _test(session, test_id, lock=True)
    if t.status not in T.EDITABLE_STATUSES:
        raise ValidationFailure("Only a test that has not opened yet can be started.")
    chat, gs = _group(session, t.chat_id)
    gate = group_rules.automation_gate(chat.type, chat.status, gs.active, gs.ready)
    if gate:
        raise ValidationFailure(f"Nothing can run in this group right now: {gate}.")
    now = store.now_utc()
    before = _snap(t)
    cfg = store.effective(session, t.chat_id, now)
    t.scheduled_for, t.window_closes_at, t.revision, t.origin, t.updated_at = now, now + timedelta(hours=int(cfg[f"{t.kind}.window_hours"])), t.revision + 1, "manual", now
    session.flush()
    key = flow.start_now_jobs(_Enq(session), _t(t), now, actor)
    audit(session, actor, "cm.test.start_now", f"test:{t.id}", before, {**_snap(t), "job": key})
    return key


def stop_now(session, actor: str, role: str, test_id: int) -> int:
    """Stop the test: no one can start any more, and every attempt still running is handed in as it stands."""
    _need(role, "test.run")
    t = _test(session, test_id)
    if t.status not in ("open", "closed"):
        raise ValidationFailure("Only an open test can be stopped.")
    before = _snap(t)
    n = asyncio.run(flow.stop_now(_repo(session), _t(t), store.now_utc(), actor))
    session.refresh(t)
    audit(session, actor, "cm.test.stop", f"test:{t.id}", before, {**_snap(t), "handed_in": n})
    return n


def release_now(session, actor: str, role: str, test_id: int) -> str:
    """Release the results: the group summary and leaderboard, and a private report for every attempt. Needs a closed test with no one still answering."""
    _need(role, "test.run")
    t = _test(session, test_id)
    if t.status == "open":
        raise ValidationFailure("The test is still open. Stop it first (or wait for its window to close), then release the results.")
    if t.status != "closed":
        raise ValidationFailure("Only a closed test can have its results released.")
    n = _repo(session).in_progress_count(t.id)
    if n:
        raise ValidationFailure(f"{n} learner(s) are still answering. Wait for their timers, or press Stop to hand them in.")
    now = store.now_utc()
    key = make_manual_key(t, "release", now)
    _Enq(session).enqueue(key, f"{t.kind}.release", {"test_id": t.id, "rev": t.revision, "actor": actor}, t.chat_id, now)
    audit(session, actor, "cm.test.release_now", f"test:{t.id}", {"status": t.status}, {"job": key})
    return key


def make_manual_key(t: CmTest, step: str, now: datetime) -> str:
    from app.cm.jobs import make_key

    return make_key(t.chat_id, t.local_date, f"t{t.id}r{t.revision}.{step}.m{int(now.timestamp())}")


def allow_retake(session, actor: str, role: str, test_id: int, learner_id: str = "", everyone: str = "") -> None:
    """Allow one more attempt: for one learner, or for everyone. While the test is open. The better attempt counts."""
    _need(role, "test.run")
    t = _test(session, test_id, lock=True)
    if t.status != "open":
        raise ValidationFailure("A retake can only be allowed while the test is open. Extend it first if it has closed.")
    before = {"allow_retake": t.allow_retake, "learners": list(t.retake_learners or [])}
    if everyone == "1":
        t.allow_retake = True
    elif learner_id.strip().lstrip("-").isdigit():
        t.retake_learners = sorted({*(int(x) for x in (t.retake_learners or [])), int(learner_id)})
    else:
        raise ValidationFailure("Choose a learner, or allow a retake for everyone.")
    t.updated_at = store.now_utc()
    audit(session, actor, "cm.test.allow_retake", f"test:{t.id}", before, {"allow_retake": t.allow_retake, "learners": list(t.retake_learners or [])})


def set_paused(session, actor: str, role: str, chat_id: int, paused: bool) -> None:
    """Pause every automatic step of the group's tests (an admin override, like the other group controls). An open test waits; Start now still works."""
    _need(role, "test.run")
    _group(session, chat_id)
    store.set_setting(session, actor, role, "test.paused", paused, chat_id, override=True)
    audit(session, actor, "cm.test.pause" if paused else "cm.test.resume", f"chat:{chat_id}", None, {"paused": paused})


def set_test_setting(session, actor: str, role: str, chat_id: int, key: str, raw: Any) -> Any:
    _need(role, "test.manage")
    if key not in TEST_SETTING_KEYS:
        raise ValidationFailure("That is not a test setting.")
    _group(session, chat_id)
    return store.set_setting(session, actor, role, key, raw, chat_id)


# ================================================================ reading, for the pages and the Overview
def overview(session, now: datetime | None = None) -> list[dict]:
    now = now or store.now_utc()
    out = []
    for chat, gs in session.execute(select(CmChat, CmGroupSettings).join(CmGroupSettings, CmGroupSettings.chat_id == CmChat.chat_id)
                                    .where(CmChat.type.in_(group_rules.GROUP_TYPES), CmChat.status != "removed").order_by(CmChat.chat_id.desc())).all():
        cfg = store.effective(session, chat.chat_id, now)
        rows = list(session.scalars(select(CmTest).where(CmTest.chat_id == chat.chat_id).order_by(CmTest.scheduled_for.desc()).limit(14)))
        items = []
        for t in rows:
            tapped = session.scalar(select(func.count()).select_from(CmTestRequest).where(CmTestRequest.test_id == t.id)) or 0
            atts = list(session.scalars(select(CmTestAttempt).where(CmTestAttempt.test_id == t.id)))
            pre = session.get(CmPreflightResult, (chat.chat_id, t.kind, t.local_date))
            items.append({"t": t, "tapped": tapped, "started": len({a.learner_id for a in atts}), "finished": len({a.learner_id for a in atts if a.status != "in_progress"}),
                          "undelivered": session.scalar(select(func.count()).select_from(CmTestRequest).where(CmTestRequest.test_id == t.id, CmTestRequest.delivered_at.is_(None))) or 0,
                          "questions": int((t.plan or {}).get("chosen", 0)), "preflight": pre.status if pre is not None else ""})
        tz_ok = layers.valid_timezone(chat.timezone)
        out.append({"chat": chat, "gs": gs, "cfg": cfg, "items": items, "tz_ok": tz_ok, "paused": bool(cfg.get("paused") or cfg.get("test.paused")),
                    "mock_time": cfg.get("schedule.group.mock_test_time"), "exam_first": cfg.get("exam.first_date"), "weeks": cfg.get("schedule.group.exam_every_weeks"),
                    "settings": [{"key": k, "label": SETTING_LABELS[k], "value": cfg.get(k)} for k in TEST_SETTING_KEYS],
                    "upcoming": [(k, d) for k, d in T.planned_days(local_today(now, chat.timezone), cfg)] if tz_ok else []})
    return out


def detail(session, test_id: int) -> dict | None:
    import json

    t = session.get(CmTest, test_id)
    if t is None:
        return None
    qs = list(session.scalars(select(CmTestQuestion).where(CmTestQuestion.test_id == t.id).order_by(CmTestQuestion.position)))
    atts = list(session.scalars(select(CmTestAttempt).where(CmTestAttempt.test_id == t.id).order_by(CmTestAttempt.score.desc().nulls_last(), CmTestAttempt.id)))
    reqs = list(session.scalars(select(CmTestRequest).where(CmTestRequest.test_id == t.id).order_by(CmTestRequest.requested_at)))
    msgs = list(session.scalars(select(CmTestMessage).where(CmTestMessage.test_id == t.id).order_by(CmTestMessage.id)))
    editable = [{k: v for k, v in {"section": q.section, "concept": q.concept, "type": q.type, "text": q.text, "options": list(q.options or []), "correct": q.correct_answer,
                                   "marking_rule": q.marking_rule if not q.options else None,
                                   **({"keywords": q.accepted} if q.marking_rule == "keywords" else {"accepted": list(q.accepted or [])} if q.marking_rule in ("exact", "accepted") else {}),
                                   "explanation": q.explanation, "wrong_notes": dict(q.wrong_notes or {}), "examples": list(q.examples or [])}.items() if v not in (None, [], {}, "")} for q in qs]
    return {"t": t, "chat": session.get(CmChat, t.chat_id), "questions": qs, "attempts": atts, "requests": reqs, "messages": msgs, "touched": bool(reqs or atts),
            "json": json.dumps(editable, indent=2, ensure_ascii=False), "label": T.LABELS[t.kind], "preflight": session.get(CmPreflightResult, (t.chat_id, t.kind, t.local_date)),
            "in_progress": sum(1 for a in atts if a.status == "in_progress"), "type_labels": __import__("app.cm.assign_rules", fromlist=["x"]).TYPE_LABELS}


def test_counts(session, now: datetime | None = None) -> dict[str, int]:
    """Numbers for the Overview health tile (merged into store.counts()). Empty when no group is connected."""
    now = now or store.now_utc()

    def n(stmt):
        return session.scalar(stmt) or 0
    groups = n(select(func.count()).select_from(CmGroupSettings).join(CmChat, CmChat.chat_id == CmGroupSettings.chat_id).where(CmChat.status == "active", CmGroupSettings.active.is_(True)))
    if not groups:
        return {}
    soon = now + timedelta(hours=36)
    unscheduled = 0
    for chat, _gs in session.execute(select(CmChat, CmGroupSettings).join(CmGroupSettings, CmGroupSettings.chat_id == CmChat.chat_id)
                                     .where(CmChat.status == "active", CmGroupSettings.active.is_(True), CmChat.type.in_(group_rules.GROUP_TYPES))).all():
        cfg = store.effective(session, chat.chat_id, now)
        if cfg.get("mock.enabled", True) and not cfg.get("schedule.group.mock_test_time"):
            unscheduled += 1
    return {"tests_groups": groups, "tests_unscheduled": unscheduled,
            "tests_open": n(select(func.count()).select_from(CmTest).where(CmTest.status == "open")),
            "tests_not_ready_soon": n(select(func.count()).select_from(CmTest).where(CmTest.status.in_(("planned", "draft")), CmTest.scheduled_for <= soon, CmTest.scheduled_for > now)),
            "tests_unreleased": n(select(func.count()).select_from(CmTest).where(CmTest.status == "closed", CmTest.closed_at < now - timedelta(hours=12))),
            "tests_missed_week": n(select(func.count()).select_from(CmTest).where(CmTest.status == "missed", CmTest.scheduled_for >= now - timedelta(days=7))),
            "tests_undelivered": n(select(func.count()).select_from(CmTestRequest).where(CmTestRequest.delivered_at.is_(None), CmTestRequest.requested_at < now - timedelta(minutes=10),
                                                                                       CmTestRequest.requested_at > now - timedelta(days=3))),
            "tests_results_stuck": n(select(func.count()).select_from(CmTestAttempt).where(CmTestAttempt.result_status == "sending", CmTestAttempt.updated_at < now - timedelta(minutes=30))),
            "tests_results_unconfirmed": n(select(func.count()).select_from(CmTestAttempt).where(CmTestAttempt.result_status == "unconfirmed", CmTestAttempt.updated_at > now - timedelta(days=7))),
            "tests_total": n(select(func.count()).select_from(CmTest))}
