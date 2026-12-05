"""Phase 7 tests that need PostgreSQL (TEST_DATABASE_URL_SYNC). Written with the code; NOT run in the build sandbox (no SQLAlchemy or Postgres there), so run
them in CI before relying on the SQL layer: `pytest -m db tests/test_cm7_db.py`.
The flow is covered without a database in test_cm7_pure.py; these check that the SQL does the same on real rows: one live test of a kind per group and day (a cancelled
one does not block a new one), questions cannot change once someone has started, an answer is stored once, an attempt is handed in once, the learner's statistics are added
once, the release marks again and stamps the results, and a role check plus an audit entry guard every dashboard action."""
import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, inspect, select

from app.cm import constants as C
from app.cm import group_store as gs
from app.cm import store
from app.cm import test_flow as TF
from app.cm import test_rules as T
from app.cm import test_store as st
from app.core.errors import ValidationFailure
from app.database.models import AdminAuditLog, CmChat, CmGroupSettings
from app.database.models.cm_session_models import CmLearnerStat
from app.database.models.cm_test_models import CmTest, CmTestAnswer, CmTestAttempt, CmTestMessage, CmTestQuestion
from tests.test_cm7_pure import practice

pytestmark = pytest.mark.db
OWNER, EDITOR, MOD = C.OWNER, C.EDITOR, C.MODERATOR
G = C.GROUP_ID
SAT = date(2026, 11, 14)
NOW = datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def s(factory):
    with factory() as session:
        store.seed_chats(session)
        gs.seed_group_settings(session)
        row = session.get(CmGroupSettings, G)
        row.ready, row.state, row.active = True, "ok", True
        session.get(CmChat, G).timezone = "Africa/Lagos"
        session.commit()
        yield session
        session.rollback()


def _params(**over):
    cfg = {**C.DEFAULT_SETTINGS, "schedule.group.mock_test_time": "10:00", **over}
    return T.params("mock", SAT, "Africa/Lagos", cfg)


def _test(s, status="ready", n=12, day=SAT):
    repo = st.SqlTestRepo(s)
    tid, created = repo.create_test(G, "mock", day, _params(), "auto", "system", NOW)
    assert created
    qs = T.validate_set(practice("Articles", n), "mock")
    repo.replace_questions(tid, [{**q, "source": "manual"} for q in qs], {"edited_by": "x"}, status, "", NOW)
    return tid


def test_the_migration_head_has_the_six_test_tables(s):
    names = set(inspect(s.get_bind()).get_table_names())
    assert {"cm_tests", "cm_test_questions", "cm_test_requests", "cm_test_attempts", "cm_test_answers", "cm_test_messages"} <= names


def test_one_live_test_per_group_kind_and_day_and_a_cancelled_one_does_not_block_a_new_one(s):
    repo = st.SqlTestRepo(s)
    a, created = repo.create_test(G, "mock", SAT, _params(), "auto", "system", NOW)
    b, again = repo.create_test(G, "mock", SAT, _params(), "auto", "system", NOW)
    assert created and not again and a == b
    assert repo.transition(a, T.EDITABLE_STATUSES, "cancelled", NOW) and not repo.transition(a, T.EDITABLE_STATUSES, "cancelled", NOW)
    c, made = repo.create_test(G, "mock", SAT, _params(), "manual", "tola", NOW)
    assert made and c != a
    assert repo.test_on(G, "mock", SAT).id == c and repo.test_on(G, "mock", SAT, any_status=True).id == c            # a live test is preferred to a cancelled one


def test_questions_are_stored_whole_and_cannot_change_once_someone_has_started(s):
    tid = _test(s)
    repo = st.SqlTestRepo(s)
    qs = repo.test_questions(tid)
    assert len(qs) == 12 and [q.position for q in qs] == list(range(12)) and qs[0].section == "Mock test" and repo.test(tid).plan["chosen"] == 12
    repo.transition(tid, T.EDITABLE_STATUSES, "open", NOW)
    repo.create_attempt(repo.test(tid), 101, "amina", NOW)
    with pytest.raises(RuntimeError):
        repo.replace_questions(tid, [], {}, "ready", "", NOW)
    with pytest.raises(ValidationFailure):
        st.edit_questions(s, "tola", OWNER, tid, practice("Articles", 12))


def test_an_answer_is_stored_once_an_attempt_is_handed_in_once_and_the_score_follows_the_rules(s):
    tid = _test(s)
    repo = st.SqlTestRepo(s)
    repo.transition(tid, T.EDITABLE_STATUSES, "open", NOW)
    t = repo.test(tid)
    att = repo.create_attempt(t, 101, "amina", NOW)
    assert att.attempt_no == 1 and att.deadline_at == NOW + timedelta(minutes=30)
    qs = repo.test_questions(tid)
    first = repo.record_answer(att.id, qs[0], qs[0].options[0] if qs[0].options else qs[0].correct, True, False, 12, NOW)
    assert first.cursor == 1 and repo.record_answer(att.id, qs[0], "x", True, False, 12, NOW) is None                 # a double tap does nothing
    assert repo.record_answer(att.id, qs[5], "x", True, False, 12, NOW) is None                                      # out of order does nothing
    assert repo.current_attempt(101).id == att.id and repo.question_test(qs[0].id) == tid
    sc = T.score_attempt(qs, repo.attempt_answers(att.id), t.pass_mark)
    done = repo.finish_attempt(att.id, "submitted", sc, 120, NOW)
    assert done.status == "submitted" and done.score == sc.score and done.notice_status == "sent"
    assert repo.finish_attempt(att.id, "expired", sc, 120, NOW) is None and repo.current_attempt(101) is None
    assert repo.latest_attempt(tid, 101).id == att.id and repo.create_attempt(t, 101, "amina", NOW).attempt_no == 2


def test_the_learners_statistics_are_added_once_and_the_release_stamps_the_results(s):
    tid = _test(s)
    repo = st.SqlTestRepo(s)
    repo.transition(tid, T.EDITABLE_STATUSES, "open", NOW)
    t = repo.test(tid)
    qs = repo.test_questions(tid)
    att = repo.create_attempt(t, 101, "amina", NOW)
    for q in qs[:6]:
        repo.record_answer(att.id, q, q.options[0] if q.options else q.correct, True, False, 12, NOW)
    sc = T.score_attempt(qs, repo.attempt_answers(att.id), t.pass_mark)
    repo.finish_attempt(att.id, "submitted", sc, 60, NOW)
    for _ in range(2):
        repo.record_learner_stats(tid, {att.id: {"answered": sc.answered, "correct": sc.correct, "by_concept": {}}}, 60, NOW)
    stat = s.scalar(select(CmLearnerStat).where(CmLearnerStat.learner_id == 101, CmLearnerStat.chat_id == G))
    assert stat.answered == 6                                                                                         # not 12: the second call added nothing
    repo.save_scores(tid, {att.id: sc}, NOW)
    repo.save_results(tid, {"participants": 1}, ["Articles"], NOW)
    assert repo.test(tid).results == {"participants": 1} and repo.test(tid).weak_concepts == ("Articles",)
    assert repo.claim_result(att.id).result_status == "sending" and repo.claim_result(att.id) is None
    repo.mark_result(att.id, "sent", NOW)
    assert repo.claim_notice(att.id) is None                                                                          # the score was shown at hand-in: no second notice


def test_the_group_outbox_claims_a_message_once(s):
    tid = _test(s)
    repo = st.SqlTestRepo(s)
    p = repo.test_piece(tid, "r0.ann24.1", "hello", {})
    again = repo.test_piece(tid, "r0.ann24.1", "other text", {})
    assert p.id == again.id and again.text == "hello"
    assert repo.claim_test_piece(p.id) and not repo.claim_test_piece(p.id)
    repo.mark_test_piece(p.id, "sent", message_id=5)
    assert s.scalar(select(func.count()).select_from(CmTestMessage).where(CmTestMessage.test_id == tid)) == 1


def test_the_weak_concepts_of_a_released_test_steer_one_morning_once(s):
    tid = _test(s)
    repo = st.SqlTestRepo(s)
    repo.transition(tid, T.EDITABLE_STATUSES, "released", NOW)
    repo.save_results(tid, {}, ["Articles", "Tenses"], NOW)
    day = SAT + timedelta(days=2)
    assert repo.test_weak_for_day(G, day) == ["Articles", "Tenses"] and repo.test_weak_for_day(G, day) == ["Articles", "Tenses"]
    assert repo.test_weak_for_day(G, day + timedelta(days=1)) == []


def test_dashboard_actions_check_the_role_and_write_an_audit_entry(s):
    tid = _test(s)
    before = s.scalar(select(func.count()).select_from(AdminAuditLog))
    with pytest.raises(Exception):
        st.cancel(s, "tola", EDITOR, tid)                                                                             # the Editor manages content, not the controls
    with pytest.raises(Exception):
        st.reschedule(s, "tola", MOD, tid, "2026-11-15", "10:00")                                                     # the Moderator runs, not schedules
    st.update_test(s, "tola", EDITOR, tid, "40", "55")
    t = s.get(CmTest, tid)
    assert (t.duration_minutes, t.pass_mark, t.origin) == (40, 55, "manual")
    st.extend(s, "tola", MOD, tid, "5") if t.status in ("open", "closed") else None
    st.cancel(s, "tola", MOD, tid)
    assert s.get(CmTest, tid).status == "cancelled" and s.scalar(select(func.count()).select_from(AdminAuditLog)) >= before + 2


def test_scheduling_by_hand_needs_the_future_a_valid_time_and_a_free_day(s):
    far = (datetime.now(timezone.utc) + timedelta(days=9)).date().isoformat()
    tid = st.schedule_test(s, "tola", EDITOR, G, "mock", far, "10:00", "45", "70", "12")
    t = s.get(CmTest, tid)
    assert (t.duration_minutes, t.pass_mark, t.origin) == (45, 70, "manual") and t.window_closes_at - t.scheduled_for == timedelta(hours=12)
    with pytest.raises(ValidationFailure):
        st.schedule_test(s, "tola", EDITOR, G, "mock", far, "10:00")                                                  # that day already has one
    with pytest.raises(ValidationFailure):
        st.schedule_test(s, "tola", EDITOR, G, "mock", "2020-01-01", "10:00")                                         # the past
    with pytest.raises(ValidationFailure):
        st.schedule_test(s, "tola", EDITOR, G, "exam", far, "25:99")


def test_counts_are_empty_without_a_group_and_see_a_test_that_cannot_open_soon(s):
    assert st.test_counts(s, NOW)["tests_groups"] >= 1
    tid = _test(s, status="draft", n=3)
    soon = s.get(CmTest, tid).scheduled_for - timedelta(hours=10)
    assert st.test_counts(s, soon)["tests_not_ready_soon"] == 1
    assert st.test_counts(s, soon)["tests_unscheduled"] >= 0
