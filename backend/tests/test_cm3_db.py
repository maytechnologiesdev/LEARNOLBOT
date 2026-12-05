"""Phase 3 tests that need PostgreSQL (TEST_DATABASE_URL_SYNC). Written with the code; NOT run in the build sandbox (no SQLAlchemy
or Postgres there), so run them in CI before relying on the SQL layer: `pytest -m db tests/test_cm3_db.py`.
The flow is covered without a database in test_cm3_pure.py; these check that SqlSessionRepo, the answer ingestion and the Sessions
operations do the same on real rows (atomic close, one answer per learner, skipped rows, stats, the job chain, pause/resume/cancel)."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.cm import constants as C
from app.cm import group_store as gs
from app.cm import jobs, store
from app.cm import session_flow as flow
from app.cm import session_rules as R
from app.cm import session_store as ss
from app.core.errors import ValidationFailure
from app.database.models import (AdminAuditLog, CmConceptStat, CmGroupSettings, CmJob, CmLearnerStat, CmQuestion, CmResponse, CmSession,
                                 CmSessionMessage)
from tests.test_cm3_pure import FakeGw, plan_with

pytestmark = pytest.mark.db
OWNER, EDITOR, MOD = C.OWNER, C.EDITOR, C.MODERATOR
G = C.GROUP_ID


@pytest.fixture
def s(factory):
    with factory() as session:
        store.seed_chats(session)
        gs.seed_group_settings(session)
        row = session.get(CmGroupSettings, G)
        row.ready, row.state = True, "ok"                        # the preflight has passed
        session.commit()
        yield session
        session.rollback()


class Clock:
    def __init__(self):
        self.now = datetime.now(timezone.utc)

    def __call__(self):
        return self.now


def _classroom(s, clock, gw):
    @contextmanager
    def repo_cm():
        yield ss.SqlSessionRepo(s)
    handlers = flow.make_handlers(repo_cm, gw, clock)

    def tick(seconds=0):
        clock.now += timedelta(seconds=seconds)
        return asyncio.run(jobs.run_due(store.SqlJobStore(s), lambda *a: None, clock.now, handlers=handlers))
    return tick


def _answer(s, clock, learner, correct=True, qid=None):
    q = s.scalar(select(CmQuestion).where(CmQuestion.status == "open")) if qid is None else s.get(CmQuestion, qid)
    pick = q.correct_answer if correct else next(o for o in q.options if o != q.correct_answer)
    out = ss.record_answer(s, R.AnswerEvent(q.telegram_poll_id, learner, (q.options.index(pick),), clock.now + timedelta(seconds=7), f"user{learner}"))
    s.commit()
    return out


def test_a_session_runs_end_to_end_on_real_rows(s):
    clock, gw = Clock(), FakeGw()
    sid, _ = ss.create_session(s, "tola", OWNER, G, plan_with(n_questions=2, concepts=1), "class", "Real rows")
    s.commit()
    tick = _classroom(s, clock, gw)
    tick()
    assert s.get(CmSession, sid, populate_existing=True).status == "running" and len(gw.polls) == 1
    for lid in range(1, 6):
        assert _answer(s, clock, lid) == "recorded"
    assert _answer(s, clock, 6, correct=False) == "recorded"
    tick(70)
    sess = s.get(CmSession, sid, populate_existing=True)
    assert sess.status == "done"
    r = s.scalars(select(CmResponse)).all()[0]
    assert r.response_seconds == pytest.approx(7, abs=0.5) and r.attempt_no == 1 and r.skipped is False and r.correct_answer and r.answer
    q = s.scalar(select(CmQuestion))
    assert (q.status, q.responders, q.correct_count) == ("closed", 6, 5)
    assert s.get(CmConceptStat, (G, "idea 1")).attempts == 6
    ls = s.get(CmLearnerStat, (1, G))
    assert ls.answered == 1 and ls.correct == 1 and ls.username_snapshot == "user1"
    assert s.scalar(select(CmSessionMessage).where(CmSessionMessage.status != "sent")) is None
    actions = {a.action for a in s.scalars(select(AdminAuditLog))}
    assert {"cm.session.create", "cm.session.start", "cm.session.done"} <= actions


def test_answer_ingestion_branches_and_one_answer_per_learner(s):
    clock, gw = Clock(), FakeGw()
    sid, _ = ss.create_session(s, "tola", OWNER, G, plan_with(), "class")
    s.commit()
    _classroom(s, clock, gw)()
    q = s.scalar(select(CmQuestion))
    ev = lambda lid, ids, plus=0: R.AnswerEvent(q.telegram_poll_id, lid, tuple(ids), clock.now + timedelta(seconds=plus), None)    # noqa: E731
    assert ss.record_answer(s, R.AnswerEvent("nope", 1, (0,), clock.now)) == "unknown_poll"
    assert ss.record_answer(s, ev(1, [])) == "ignored" and ss.record_answer(s, ev(1, [0, 1])) == "ignored"
    assert ss.record_answer(s, ev(1, [0])) == "recorded" and ss.record_answer(s, ev(1, [1])) == "duplicate"
    assert ss.record_answer(s, ev(2, [0], plus=60 + R.ANSWER_GRACE_SECONDS + 1)) == "late"
    assert s.scalar(select(CmResponse).where(CmResponse.learner_id == 2)) is None
    flow_repo = ss.SqlSessionRepo(s)
    flow_repo.close_question(q.id, clock.now, False)
    s.commit()
    assert ss.record_answer(s, ev(3, [0])) == "closed"


def test_closing_a_question_twice_counts_nothing_twice_and_records_skips(s):
    clock, gw = Clock(), FakeGw()
    sid, _ = ss.create_session(s, "tola", OWNER, G, plan_with(n_questions=1, concepts=2), "class")
    s.commit()
    tick = _classroom(s, clock, gw)
    tick()
    for lid in (1, 2, 3):
        _answer(s, clock, lid)
    tick(70)                                                       # question 2 is now open; learner 3 will not answer it
    q1 = s.scalars(select(CmQuestion).order_by(CmQuestion.id)).first()
    repo = ss.SqlSessionRepo(s)
    repo.close_question(q1.id, clock.now, False)
    repo.close_question(q1.id, clock.now, False)
    assert s.get(CmConceptStat, (G, "idea 1")).attempts == 3
    _answer(s, clock, 1)
    _answer(s, clock, 2)
    tick(70)
    skipped = s.scalars(select(CmResponse).where(CmResponse.skipped.is_(True))).all()
    assert [r.learner_id for r in skipped] == [3] and skipped[0].answer is None and skipped[0].is_correct is False


def test_pause_cancels_waiting_jobs_resume_checks_the_gate_and_cancel_ends_it(s):
    clock, gw = Clock(), FakeGw()
    sid, _ = ss.create_session(s, "tola", OWNER, G, plan_with(), "class")
    s.commit()
    _classroom(s, clock, gw)()
    ss.pause_session(s, "tola", MOD, sid)
    s.commit()
    assert s.scalars(select(CmJob).where(CmJob.status == "pending", CmJob.idempotency_key.like(f"%:s{sid}.%"))).first() is None
    s.get(CmGroupSettings, G).ready = False
    with pytest.raises(ValidationFailure):
        ss.resume_session(s, "tola", MOD, sid)
    s.get(CmGroupSettings, G).ready = True
    ss.resume_session(s, "tola", MOD, sid)
    s.commit()
    assert s.get(CmSession, sid, populate_existing=True).status == "running"
    ss.cancel_session(s, "tola", OWNER, sid)
    s.commit()
    assert s.get(CmSession, sid, populate_existing=True).status == "cancelled"
    assert s.scalar(select(CmQuestion)).status == "closed"           # the open question was closed and counted


def test_create_is_refused_for_the_wrong_role_a_stopped_group_a_second_session_and_a_bad_plan(s):
    with pytest.raises(ValidationFailure):
        ss.create_session(s, "ed", EDITOR, G, plan_with(), "class")
    with pytest.raises(ValidationFailure):
        ss.create_session(s, "tola", OWNER, G, {"title": "x", "sections": []}, "class")
    with pytest.raises(ValidationFailure):
        ss.create_session(s, "tola", OWNER, G, plan_with(), "exam")
    ss.create_session(s, "tola", OWNER, G, plan_with(), "class")
    s.commit()
    with pytest.raises(ValidationFailure):
        ss.create_session(s, "tola", OWNER, G, plan_with(), "class")
    s.rollback()
    s.get(CmGroupSettings, G).ready = False
    with pytest.raises(ValidationFailure):
        ss.create_session(s, "tola", OWNER, G, plan_with(), "sound")


def test_the_watchdog_pauses_a_session_whose_job_was_cancelled(s):
    clock, gw = Clock(), FakeGw()
    sid, _ = ss.create_session(s, "tola", OWNER, G, plan_with(), "class")
    s.commit()
    _classroom(s, clock, gw)()
    job = s.scalar(select(CmJob).where(CmJob.status == "pending", CmJob.idempotency_key.like(f"%:s{sid}.%")))
    job.status, job.last_error = "cancelled", "Not run: the group is disconnected."
    s.commit()
    out = ss.watch_sessions()
    assert out["paused"] == 1 and s.get(CmSession, sid, populate_existing=True).status == "paused"


def test_session_settings_are_validated_and_audited(s):
    sid, _ = ss.create_session(s, "tola", OWNER, G, plan_with(), "class")
    assert ss.set_session_setting(s, "tola", MOD, sid, "mastery_threshold", "70") == 70
    with pytest.raises(ValidationFailure):
        ss.set_session_setting(s, "tola", MOD, sid, "mastery_threshold", "300")
    with pytest.raises(ValidationFailure):
        ss.set_session_setting(s, "tola", EDITOR, sid, "mastery_threshold", "70")
    assert s.get(CmSession, sid).settings["mastery_threshold"] == 70
    assert s.scalar(select(AdminAuditLog).where(AdminAuditLog.action == "cm.session.setting")) is not None
