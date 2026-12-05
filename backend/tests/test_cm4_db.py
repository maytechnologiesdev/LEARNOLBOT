"""Phase 4 tests that need PostgreSQL (TEST_DATABASE_URL_SYNC). Written with the code; NOT run in the build sandbox (no SQLAlchemy or
Postgres there), so run them in CI before relying on the SQL layer: `pytest -m db tests/test_cm4_db.py`.
The flow is covered without a database in test_cm4_pure.py; these check that SqlClassRepo, the lock records, the lesson operations and
the mistake log do the same on real rows (one transaction for the lock and its backup, one open lock per chat, a class opened or not at all,
a carry-over created exactly once, no learner anywhere in the mistake log, and a role check plus an audit entry on every dashboard action)."""
import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError

from app.cm import class_flow as cf
from app.cm import class_rules as K
from app.cm import class_store as cs
from app.cm import classroom_lock as L
from app.cm import constants as C
from app.cm import group_store as gs
from app.cm import jobs, mistakes, store
from app.cm import session_flow as flow
from app.cm import session_store as ss
from app.core.errors import ValidationFailure
from app.database.models import AdminAuditLog, CmChat, CmGroupSettings, CmJob, CmPermissionBackup, CmSession, User
from app.database.models.cm_class_models import CmClassDay, CmFeedbackCount, CmLessonPlan, CmLockState, CmMistakeLog
from tests.test_cm3_pure import plan_with

pytestmark = pytest.mark.db
OWNER, EDITOR, MOD = C.OWNER, C.EDITOR, C.MODERATOR
G = C.GROUP_ID
NOW = datetime(2026, 11, 9, 8, 0, tzinfo=timezone.utc)
DAY = date(2026, 11, 9)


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


def _lesson(topic="Articles", concepts=2, questions=2):
    p = plan_with(n_questions=questions, concepts=concepts)
    return {"topic": topic, "intro": "Small words matter.", "objectives": ["Choose a or an"], "understand": [], "estimated_minutes": None, "sections": p["sections"],
            "assessment": [{"concept": "Idea 1", "type": "multiple_choice", "text": "Final?", "options": ["alpha", "beta"], "correct": "alpha", "explanation": "Because."}]}


def _approved(s, topic="Articles", **kw):
    p, _ = cs.create_lesson(s, "tola", OWNER, G, _lesson(topic, **kw))
    cs.approve_lesson(s, "tola", OWNER, p.id, "the grammar book")
    s.commit()
    return p.id


# ================================================================ the lock record and its backup
def test_a_lock_saves_the_backup_and_the_record_together_and_unlocking_closes_both(s):
    repo = ss.SqlSessionRepo(s)
    perms = {"can_send_messages": True, "can_invite_users": True}
    bid = repo.begin_lock(G, None, perms, NOW, None)
    repo.confirm_lock(G, NOW)
    b = s.get(CmPermissionBackup, bid)
    lock = s.scalar(select(CmLockState).where(CmLockState.chat_id == G))
    assert b.original_permissions == perms and b.restored_at is None
    assert (lock.status, lock.backup_id, lock.original_permissions, lock.unlocked_at) == ("locked", bid, perms, None)
    assert repo.open_backup(G).permissions == perms
    # a second lock after a crash reuses the open backup and never saves the locked state as the original
    assert repo.begin_lock(G, None, {"can_send_messages": False}, NOW, bid) == bid
    assert s.scalar(select(func.count()).select_from(CmPermissionBackup)) == 1
    assert s.scalar(select(func.count()).select_from(CmLockState).where(CmLockState.unlocked_at.is_(None))) == 1
    repo.end_lock(G, bid, NOW + timedelta(hours=1), "the class ended")
    assert s.get(CmPermissionBackup, bid, populate_existing=True).restored_at is not None and repo.open_backup(G) is None
    lock = s.scalar(select(CmLockState).where(CmLockState.chat_id == G))
    assert lock.status == "unlocked" and lock.unlocked_at is not None and "ended" in lock.unlock_reason


def test_only_one_lock_can_be_open_per_group(s):
    s.add(CmLockState(chat_id=G, status="locked", original_permissions={}, created_at=NOW))
    s.commit()
    s.add(CmLockState(chat_id=G, status="locked", original_permissions={}, created_at=NOW))
    with pytest.raises(IntegrityError):
        s.commit()
    s.rollback()


def test_the_startup_restore_also_closes_the_lock_record(s):
    repo = ss.SqlSessionRepo(s)
    bid = repo.begin_lock(G, None, {"can_send_messages": True}, NOW, None)
    repo.confirm_lock(G, NOW)
    store.mark_restored(s, bid)
    s.commit()
    assert s.scalar(select(CmLockState).where(CmLockState.chat_id == G)).unlocked_at is not None


def test_open_locks_and_the_unlock_job_check_feed_the_reconciler(s):
    sid, _ = ss.create_session(s, "tola", OWNER, G, plan_with(), "class", "Lock me", is_test=False)
    row = s.get(CmSession, sid)
    row.settings = {**row.settings, "lock": True}                                 # a class that locks the group
    s.commit()
    repo = cs.SqlClassRepo(s)
    repo.begin_lock(G, sid, {"can_send_messages": True}, NOW, None)
    repo.confirm_lock(G, NOW)
    s.commit()
    assert repo.open_locks() == [(G, sid, "scheduled", NOW)]
    ss.pause_session(s, "mara", MOD, sid)
    s.commit()
    assert repo.open_locks()[0][2] == "paused"
    assert L.reconcile(repo.open_locks(), NOW + timedelta(minutes=5)) == [G]
    assert s.scalar(select(CmJob).where(CmJob.kind == "unlock.session")) is not None, "pausing a locked class queues an unlock"
    assert repo.unlock_job_active(G) is True


# ================================================================ opening and closing a class
def test_opening_a_class_creates_the_session_the_day_and_the_start_job_together_or_not_at_all(s):
    lid = _approved(s)
    repo = cs.SqlClassRepo(s)
    plan = K.assemble(repo.lesson(lid).as_lesson(), None)
    sid = repo.open_class(G, DAY, lid, None, plan, {"lock": True, "start_deadline": (NOW + timedelta(hours=1)).isoformat()}, plan["title"], NOW, NOW)
    sess = s.get(CmSession, sid)
    assert (sess.kind, sess.status, sess.is_test) == ("class", "scheduled", False) and sess.settings["lock"] is True and sess.plan["sections"][-1]["title"] == K.ASSESSMENT_TITLE
    day = s.scalar(select(CmClassDay).where(CmClassDay.chat_id == G, CmClassDay.day == DAY))
    assert (day.session_id, day.lesson_plan_id) == (sid, lid) and s.get(CmLessonPlan, lid).status == "scheduled"
    assert s.scalar(select(CmJob).where(CmJob.idempotency_key.like(f"%{sid}%a0%"))) is not None
    with pytest.raises(flow.SessionBlocked):                                    # another live session in the group: nothing half-created
        repo.open_class(G, DAY + timedelta(days=1), lid, None, plan, {}, "again", NOW, NOW)
    assert s.scalar(select(func.count()).select_from(CmSession)) == 1


def test_closing_a_class_marks_plans_once_and_creates_exactly_one_carry_over(s):
    lid = _approved(s, concepts=2)
    repo = cs.SqlClassRepo(s)
    plan = K.assemble(repo.lesson(lid).as_lesson(), None)
    sid = repo.open_class(G, DAY, lid, None, plan, {}, plan["title"], NOW, NOW)
    cd = repo.class_day(G, DAY)
    carry_sections, dropped = K.split_unfinished(plan, {"sec": 0, "con": 1})
    carry = {"topic": "Articles", "intro": "x", "objectives": ["o"], "understand": [], "sections": carry_sections, "for_day": DAY + timedelta(days=1)}
    repo.close_class(cd.id, sid, "unfinished", dropped, carry, NOW)
    repo.close_class(cd.id, sid, "unfinished", dropped, carry, NOW)            # closing again changes nothing
    rows = s.scalars(select(CmLessonPlan).where(CmLessonPlan.carryover_flag.is_(True))).all()
    assert len(rows) == 1 and rows[0].status == "approved" and rows[0].day == DAY + timedelta(days=1) and all(x["carried"] for x in rows[0].sections)
    assert s.get(CmLessonPlan, lid, populate_existing=True).status == "used" and s.get(CmLessonPlan, lid).used_session_id == sid
    assert repo.class_day(G, DAY).closed_at is not None and repo.class_day(G, DAY).outcome == "unfinished"
    # a cancelled class gives its lesson back
    lid2 = _approved(s, "Second")
    sid2 = None
    s.execute(CmSession.__table__.update().where(CmSession.id == sid).values(status="unfinished"))
    s.commit()
    plan2 = K.assemble(repo.lesson(lid2).as_lesson(), None)
    sid2 = repo.open_class(G, DAY + timedelta(days=2), lid2, None, plan2, {}, plan2["title"], NOW, NOW)
    cd2 = repo.class_day(G, DAY + timedelta(days=2))
    repo.close_class(cd2.id, sid2, "cancelled", [], None, NOW)
    assert s.get(CmLessonPlan, lid2, populate_existing=True).status == "approved"


def test_a_finished_unfinished_class_is_not_a_standing_amber_on_the_overview(s):
    sid, _ = ss.create_session(s, "tola", OWNER, G, plan_with(), "class", is_test=False)
    s.execute(CmSession.__table__.update().where(CmSession.id == sid).values(status="unfinished"))
    s.commit()
    assert ss.session_counts(s)["sessions_unfinished"] == 1
    s.add(CmClassDay(chat_id=G, day=DAY, session_id=sid, weak_concepts=[], dropped=[], closed_at=NOW, outcome="unfinished", created_at=NOW))
    s.commit()
    assert ss.session_counts(s)["sessions_unfinished"] == 0                     # its carry-over has been decided


# ================================================================ mistakes
def test_the_mistake_log_counts_without_ever_storing_who_or_what_was_said(s):
    msg = cs.GroupMessage(G, "supergroup", 777, "He don't like rice and she don't like beans", ("Tunde", "Bakare", "tunde_b"))
    found = mistakes.analyse(msg.text)
    assert cs.handle_message(s, msg, found, NOW) is None                       # not a learner who started the bot: no private message
    cs.handle_message(s, msg, found, NOW)
    s.commit()
    rows = s.scalars(select(CmMistakeLog)).all()
    assert rows and sum(r.count for r in rows) == 2 * len(found) and all(r.chat_id == G and r.day == DAY for r in rows)
    cols = {c.name for c in inspect(CmMistakeLog).columns}
    assert cols == {"id", "chat_id", "day", "category", "anonymised_example", "count"}, "no column may identify a learner"
    blob = " ".join(r.anonymised_example for r in rows).lower()
    assert "tunde" not in blob and "777" not in blob
    assert s.scalar(select(func.count()).select_from(CmFeedbackCount)) == 0


def test_a_private_correction_goes_only_to_a_learner_who_started_the_bot_and_stops_at_the_daily_cap(s):
    s.add(User(telegram_id=555, username_snapshot="zainab", status="active", is_reachable=True))
    s.add(User(telegram_id=556, username_snapshot="gone", status="active", is_reachable=False))
    s.commit()
    cfg = store.effective(s, G, NOW)
    cap = cfg["class.feedback_daily_cap"]
    assert cap == 3

    def send(uid):
        m = cs.GroupMessage(G, "supergroup", uid, "He don't like it at all", ("x",))
        return cs.handle_message(s, m, mistakes.analyse(m.text), NOW)
    got = [send(555) for _ in range(cap + 2)]
    assert [g is not None for g in got] == [True] * cap + [False, False]
    assert "He don't" in got[0]
    assert send(556) is None and send(999) is None                              # unreachable, and never started the bot
    assert s.get(CmFeedbackCount, (G, 555, DAY)).count == cap
    assert s.get(CmFeedbackCount, (G, 999, DAY)) is None
    store.set_setting(s, "tola", OWNER, "class.analysis_enabled", False, G)
    s.commit()
    before = s.scalar(select(func.sum(CmMistakeLog.count)))
    assert send(555) is None and s.scalar(select(func.sum(CmMistakeLog.count))) == before     # switched off: nothing is recorded


# ================================================================ the dashboard operations
def test_every_lesson_operation_checks_the_role_and_writes_an_audit_entry(s):
    with pytest.raises(ValidationFailure):
        cs.create_lesson(s, "mara", MOD, G, _lesson())                          # a moderator does not write lessons
    p, warnings = cs.create_lesson(s, "tola", EDITOR, G, _lesson())
    assert p.status == "draft" and isinstance(warnings, list)
    with pytest.raises(ValidationFailure):
        cs.approve_lesson(s, "tola", EDITOR, p.id, "  ")                         # an approval says what it was checked against
    cs.approve_lesson(s, "tola", EDITOR, p.id, "Swan, Practical English Usage")
    s.commit()
    s.refresh(p)
    assert p.status == "approved" and p.validation["manual_approval"]["checked_against"] == "Swan, Practical English Usage"
    cs.update_lesson(s, "tola", EDITOR, p.id, _lesson("Articles v2"))
    s.refresh(p)
    assert p.status == "draft" and p.approved_by is None and p.topic == "Articles v2"      # editing takes the approval away
    cs.approve_lesson(s, "tola", EDITOR, p.id, "the book")
    cs.schedule_lesson(s, "tola", EDITOR, p.id, DAY + timedelta(days=3))
    other = _approved(s, "Other")
    with pytest.raises(ValidationFailure):
        cs.schedule_lesson(s, "tola", EDITOR, other, DAY + timedelta(days=3))     # one lesson per day
    cs.flag_lesson(s, "tola", EDITOR, p.id, "the third example is wrong")
    s.refresh(p)
    assert p.status == "flagged" and p.day is None
    cs.skip_lesson(s, "tola", EDITOR, p.id)
    cs.reopen_lesson(s, "tola", EDITOR, p.id)
    s.commit()
    actions = {a.action for a in s.scalars(select(AdminAuditLog))}
    assert {"cm.class.lesson_create", "cm.class.lesson_approve", "cm.class.lesson_update", "cm.class.lesson_schedule", "cm.class.lesson_flag", "cm.class.lesson_skip", "cm.class.lesson_reopen"} <= actions


def test_a_lesson_the_ai_helper_was_unsure_about_is_flagged_and_needs_a_named_check_to_approve(s):
    p, _ = cs.create_lesson(s, "tola", OWNER, G, _lesson(), origin="generated", model_id="m1", uncertain=["Idea 2"])
    assert p.status == "flagged" and "Idea 2" in p.flag_reason and p.validation["generator_uncertain"] == ["Idea 2"]
    cs.approve_lesson(s, "tola", OWNER, p.id, "the Oxford grammar")
    s.refresh(p)
    assert p.status == "approved" and p.validation["manual_approval"]["overrode"].startswith("The AI helper")


def test_replacing_todays_topic_rebuilds_a_queued_class_and_is_refused_once_it_has_started(s):
    a, b = _approved(s, "First"), _approved(s, "Second")
    repo = cs.SqlClassRepo(s)
    chat = s.get(CmChat, G)
    today = cs._today(s, chat, store.now_utc())
    plan = K.assemble(repo.lesson(a).as_lesson(), None)
    sid = repo.open_class(G, today, a, None, plan, {}, plan["title"], NOW, NOW)
    repo.mark_announced(G, today, NOW)
    with pytest.raises(ValidationFailure):
        cs.replace_today(s, "tola", C.EDITOR, G, 9999)
    cs.replace_today(s, "mara", MOD, G, b)                                       # a moderator may override
    s.commit()
    sess = s.get(CmSession, sid, populate_existing=True)
    assert sess.title == "Second" and s.get(CmLessonPlan, a, populate_existing=True).status == "approved" and s.get(CmLessonPlan, b).status == "scheduled"
    day = repo.class_day(G, today)
    assert day.lesson_plan_id == b and day.note == "changed" and day.topic_announced_at is None       # the change is announced again
    s.execute(CmSession.__table__.update().where(CmSession.id == sid).values(status="running"))
    s.commit()
    with pytest.raises(ValidationFailure):
        cs.replace_today(s, "mara", MOD, G, a)


def test_start_class_now_queues_one_job_and_refuses_when_a_class_is_running(s):
    _approved(s)
    key = cs.start_class_now(s, "mara", MOD, G)
    s.commit()
    job = s.scalar(select(CmJob).where(CmJob.idempotency_key == key))
    assert job.kind == "class.topic" and job.payload["start_now"] is True and job.payload["actor"] == "mara"
    with pytest.raises(ValidationFailure):
        cs.start_class_now(s, "edd", EDITOR, G)                                  # starting a class is a group control
    sid, _ = ss.create_session(s, "tola", OWNER, G, plan_with(), "class", is_test=False)
    s.execute(CmSession.__table__.update().where(CmSession.id == sid).values(status="running"))
    s.commit()
    with pytest.raises(ValidationFailure):
        cs.start_class_now(s, "mara", MOD, G)


def test_unlock_now_pauses_a_running_class_first_and_queues_the_unlock(s):
    with pytest.raises(ValidationFailure):
        cs.unlock_now(s, "mara", MOD, G)                                         # nothing is locked
    sid, _ = ss.create_session(s, "tola", OWNER, G, plan_with(), "class", is_test=False)
    sess = s.get(CmSession, sid)
    sess.settings = {**sess.settings, "lock": True}
    sess.status = "running"
    s.commit()
    repo = ss.SqlSessionRepo(s)
    repo.begin_lock(G, sid, {"can_send_messages": True}, NOW, None)
    repo.confirm_lock(G, NOW)
    s.commit()
    with pytest.raises(ValidationFailure):
        cs.unlock_now(s, "edd", EDITOR, G)                                       # recovery.run is for the Owner and Moderator
    assert cs.unlock_now(s, "mara", MOD, G) == "queued"
    s.commit()
    assert s.get(CmSession, sid, populate_existing=True).status == "paused" and "unlocked by hand" in s.get(CmSession, sid).pause_reason
    job = s.scalar(select(CmJob).where(CmJob.kind == "unlock.session"))
    assert job is not None and job.payload["actor"] == "mara"
    actions = {a.action for a in s.scalars(select(AdminAuditLog))}
    assert {"cm.lock.unlock_now", "cm.session.pause"} <= actions


def test_the_unlock_job_restores_the_saved_permissions_through_the_real_job_engine(s):
    repo = ss.SqlSessionRepo(s)
    original = {"can_send_messages": True, "can_pin_messages": False}
    repo.begin_lock(G, None, original, NOW, None)
    repo.confirm_lock(G, NOW)
    s.commit()
    assert store.request_unlock(s, G, "mara", "unlock now") is True
    s.commit()

    class Gw:
        def __init__(self):
            self.calls = []

        async def set_chat_permissions(self, chat_id, permissions):
            self.calls.append(permissions)
    gw = Gw()
    from contextlib import contextmanager

    @contextmanager
    def cm():
        yield cs.SqlClassRepo(s)
    handlers = cf.make_handlers(cm, gw, lambda: NOW)
    counts = asyncio.run(jobs.run_due(store.SqlJobStore(s), lambda *a: None, store.now_utc() + timedelta(seconds=5), handlers=handlers))
    assert counts["done"] == 1 and gw.calls == [original]
    assert repo.open_backup(G) is None and s.scalar(select(CmLockState)).unlocked_at is not None
    assert store.request_unlock(s, G, "mara", "again") is False                  # nothing left to unlock


def test_the_classroom_page_and_the_overview_numbers_read_real_rows(s):
    lid = _approved(s)
    overview = cs.classroom_overview(s, NOW)
    g = next(x for x in overview if x["chat"].chat_id == G)
    assert g["tz_ok"] and g["runway"] == 1 and g["lock"] is None and g["digest"]["total"] == 0
    d = cs.get_lesson(s, lid)
    assert d["p"].id == lid and d["minutes"] >= 5 and "sections" in d["json"]
    counts = cs.class_counts(s, NOW)
    assert counts["classes_groups"] >= 1 and counts["classes_runway"] == 1 and counts["locks_open"] == 0
    assert cs.lesson_status_counts(s, G)["approved"] == 1
    assert [p.id for p in cs.list_lessons(s, G, "approved")] == [lid]
    ss.SqlSessionRepo(s).begin_lock(G, None, {}, NOW - timedelta(hours=6), None)
    s.commit()
    stale = cs.class_counts(s, NOW)
    assert stale["locks_open"] == 1 and stale["locks_stale"] == 1 and stale["locks_too_long"] == 1


def test_old_feedback_counters_are_purged_and_the_migration_head_has_the_new_tables(s):
    s.add(CmFeedbackCount(chat_id=G, learner_id=1, day=DAY - timedelta(days=5), count=3))
    s.add(CmFeedbackCount(chat_id=G, learner_id=1, day=DAY, count=1))
    s.commit()
    assert cs.purge_feedback_counts(s, NOW) == 1 and s.scalar(select(func.count()).select_from(CmFeedbackCount)) == 1
    names = set(inspect(s.get_bind()).get_table_names())
    assert {"cm_lesson_plans", "cm_class_days", "cm_mistake_log", "cm_lock_state", "cm_feedback_counts"} <= names
