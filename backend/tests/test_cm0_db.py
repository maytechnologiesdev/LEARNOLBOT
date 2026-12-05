"""Phase 0 tests that need PostgreSQL (TEST_DATABASE_URL_SYNC). Written with the code; NOT run in the build sandbox
(no SQLAlchemy or Postgres there), so run them in CI before relying on the SQL layer."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError

from app.cm import constants as C, jobs, store
from app.core.errors import ValidationFailure
from app.database.models import AdminAuditLog, AdminNotification, CmActivity, CmAdmin, CmAlert, CmChat, CmDeadJob, CmJob

pytestmark = pytest.mark.db
NOW = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def s(factory):
    with factory() as session:
        yield session
        session.rollback()


def _alert_sink(s):
    return lambda sev, typ, chat, msg: store.raise_alert(s, sev, typ, chat, msg, NOW)


def test_first_run_registers_channel_and_group(s):
    store.seed_chats(s); s.commit()
    store.seed_chats(s); s.commit()                                                   # second run changes nothing
    chats = {c.chat_id: c for c in s.scalars(select(CmChat))}
    assert set(chats) == {C.CHANNEL_ID, C.GROUP_ID}
    assert chats[C.CHANNEL_ID].type == "channel" and chats[C.CHANNEL_ID].username == "MAYLEARNOLS"
    assert chats[C.GROUP_ID].type == "supergroup" and chats[C.GROUP_ID].username == "maylearnol"
    assert all(c.timezone is None for c in chats.values())                            # open item: no schedule until set
    assert len(list(s.scalars(select(CmActivity).where(CmActivity.event == "chat.registered")))) == 2


def test_seed_never_overwrites_an_edit(s):
    store.seed_chats(s); s.commit()
    store.set_chat_timezone(s, "web:owner", C.OWNER, C.GROUP_ID, "Africa/Lagos"); s.commit()
    store.seed_chats(s); s.commit()
    assert s.get(CmChat, C.GROUP_ID).timezone == "Africa/Lagos"


def test_timezone_validation_roles_and_audit(s):
    store.seed_chats(s); s.commit()
    with pytest.raises(ValidationFailure):
        store.set_chat_timezone(s, "web:o", C.OWNER, C.GROUP_ID, "Mars/Base")
    with pytest.raises(ValidationFailure):
        store.set_chat_timezone(s, "web:m", C.MODERATOR, C.GROUP_ID, "Africa/Lagos")      # Moderator may not edit schedules
    store.set_chat_timezone(s, "web:e", C.EDITOR, C.GROUP_ID, "Africa/Lagos"); s.commit()
    row = s.scalar(select(AdminAuditLog).where(AdminAuditLog.action == "cm.chat.timezone").order_by(AdminAuditLog.id.desc()))
    assert row.before == {"timezone": None} and row.after == {"timezone": "Africa/Lagos"}


def test_duplicate_update_is_ignored_once_and_reclaimed_when_stale(s):
    assert store.claim_update(s, "student", 1001, NOW) is True
    assert store.claim_update(s, "student", 1001, NOW + timedelta(seconds=5)) is False       # still processing
    assert store.claim_update(s, "student", 1001, NOW + timedelta(seconds=90)) is True       # process died: hand it out again
    store.complete_update(s, "student", 1001)
    assert store.claim_update(s, "student", 1001, NOW + timedelta(days=1)) is False          # finished: never again
    assert store.claim_update(s, "admin", 1001, NOW) is True                                 # separate bot, separate sequence
    assert store.claim_update(s, "student", 1002, NOW) is True
    store.release_update(s, "student", 1002)
    assert store.claim_update(s, "student", 1002, NOW) is True                               # released after a failure


def test_purge_keeps_recent_updates(s):
    store.claim_update(s, "student", 1, NOW - timedelta(days=8)); store.claim_update(s, "student", 2, NOW)
    assert store.purge_updates(s, NOW) == 1


def test_jobs_end_to_end_dead_letter_and_alert(s):
    st = store.SqlJobStore(s)
    key = jobs.make_key(C.CHANNEL_ID, NOW.date(), "word")
    job, created = st.enqueue(key, "post.word", {}, C.CHANNEL_ID, NOW)
    assert created and st.enqueue(key, "post.word", {}, C.CHANNEL_ID, NOW)[1] is False
    s.commit()

    async def boom(j):
        raise RuntimeError("telegram said no")

    t = NOW
    for _ in range(8):
        asyncio.run(jobs.run_due(st, _alert_sink(s), t, handlers={"post.word": boom}))
        t += timedelta(hours=1)
    s.commit()
    row = s.scalar(select(CmJob).where(CmJob.idempotency_key == key))
    assert row.status == "dead" and row.attempts == 4
    assert len(list(s.scalars(select(CmDeadJob).where(CmDeadJob.job_id == row.job_id)))) == 1
    alert = s.scalar(select(CmAlert).where(CmAlert.type == "job_dead"))
    assert alert.severity == "warning" and alert.chat_id == C.CHANNEL_ID and alert.occurrences == 1


def test_stuck_running_job_is_resumed_not_repeated(s):
    st = store.SqlJobStore(s)
    st.enqueue("1:2026-11-06:a", "k", {}, None, NOW); st.enqueue("1:2026-11-06:b", "k", {}, None, NOW + timedelta(seconds=1))
    s.commit()
    ran = []

    async def ok(j):
        ran.append(j.idempotency_key)

    asyncio.run(jobs.run_due(st, _alert_sink(s), NOW, limit=1, handlers={"k": ok}))           # a done
    st.claim_due(NOW + timedelta(seconds=2), 1)                                               # b claimed, then "crash"
    assert jobs.recover_stuck(st, _alert_sink(s), NOW + timedelta(minutes=10)) == 1
    asyncio.run(jobs.run_due(st, _alert_sink(s), NOW + timedelta(minutes=10), handlers={"k": ok}))
    assert ran == ["1:2026-11-06:a", "1:2026-11-06:b"]


def test_alert_grouping_and_owner_notification(s):
    a1 = store.raise_alert(s, "warning", "post_failed", C.GROUP_ID, "first", NOW)
    a2 = store.raise_alert(s, "warning", "post_failed", C.GROUP_ID, "second", NOW + timedelta(minutes=1))
    assert a1.id == a2.id and a2.occurrences == 2 and a2.message == "second"
    assert len(list(s.scalars(select(AdminNotification).where(AdminNotification.kind == "cm_alert")))) == 1   # repeat is silent
    a3 = store.raise_alert(s, "critical", "post_failed", C.GROUP_ID, "worse", NOW + timedelta(minutes=2))
    assert a3.severity == "critical" and len(list(s.scalars(select(AdminNotification).where(AdminNotification.kind == "cm_alert")))) == 2
    store.raise_alert(s, "info", "fyi", None, "just so you know", NOW)
    assert len(list(s.scalars(select(AdminNotification).where(AdminNotification.kind == "cm_alert")))) == 2   # info: dashboard only
    store.alert_action(s, "web:m", C.MODERATOR, a1.id, "acknowledge")
    store.alert_action(s, "web:m", C.MODERATOR, a1.id, "note", "looking into it")
    store.alert_action(s, "web:m", C.MODERATOR, a1.id, "resolve")
    assert a1.status == "resolved" and "looking into it" in a1.notes
    a4 = store.raise_alert(s, "warning", "post_failed", C.GROUP_ID, "again", NOW + timedelta(hours=1))
    assert a4.id != a1.id                                                                       # a resolved alert is not reopened
    with pytest.raises(ValidationFailure):
        store.alert_action(s, "web:e", C.EDITOR, a4.id, "resolve")                              # Editor may not manage alerts


def test_settings_layers_roles_and_audit(s):
    store.seed_chats(s); s.commit()
    assert store.effective(s, C.GROUP_ID, NOW)["mastery_threshold"] == 60
    store.set_setting(s, "web:o", C.OWNER, "mastery_threshold", "70")
    assert store.effective(s, C.GROUP_ID, NOW)["mastery_threshold"] == 70
    store.set_setting(s, "web:e", C.EDITOR, "mastery_threshold", "80", chat_id=C.GROUP_ID)
    assert store.effective(s, C.GROUP_ID, NOW)["mastery_threshold"] == 80
    assert store.effective(s, C.CHANNEL_ID, NOW)["mastery_threshold"] == 70
    store.set_setting(s, "web:m", C.MODERATOR, "mastery_threshold", "90", chat_id=C.GROUP_ID, override=True, expires_at=NOW + timedelta(days=1))
    assert store.effective(s, C.GROUP_ID, NOW)["mastery_threshold"] == 90
    assert store.effective(s, C.GROUP_ID, NOW + timedelta(days=2))["mastery_threshold"] == 80   # override expired
    with pytest.raises(ValidationFailure):
        store.set_setting(s, "web:e", C.EDITOR, "mastery_threshold", "50")                      # global needs Owner
    with pytest.raises(ValidationFailure):
        store.set_setting(s, "web:o", C.OWNER, "mastery_threshold", "500")                      # out of range
    with pytest.raises(ValidationFailure):
        store.set_setting(s, "web:o", C.OWNER, "no_such_key", "1")
    s.commit()
    rows = list(s.scalars(select(AdminAuditLog).where(AdminAuditLog.action == "cm.setting.set")))
    assert any(r.before == {"value": 70} or r.before is None for r in rows) and len(rows) >= 3


def test_audit_log_is_append_only(s):
    store.set_setting(s, "web:o", C.OWNER, "min_responders", "6"); s.commit()
    with pytest.raises(DBAPIError):
        s.execute(update(AdminAuditLog).values(actor="someone else")); s.commit()


def test_role_lookup(s):
    assert store.role_for(s, web_username="x", is_super=True) == C.OWNER
    assert store.role_for(s, web_username="nobody") is None
    store.set_admin(s, "web:o", C.OWNER, "Ada", C.EDITOR, None, "ada"); s.commit()
    assert store.role_for(s, web_username="ada") == C.EDITOR
    with pytest.raises(ValidationFailure):
        store.set_admin(s, "web:e", C.EDITOR, "Eve", C.OWNER, None, "eve")                      # only the Owner assigns roles
    store.deactivate_admin(s, "web:o", C.OWNER, s.scalar(select(CmAdmin.admin_id).where(CmAdmin.web_username == "ada"))); s.commit()
    assert store.role_for(s, web_username="ada") is None


def test_permission_backup_cannot_be_overwritten_and_restores_after_restart(s):
    first = store.save_permission_backup(s, C.GROUP_ID, 7, {"can_send_messages": True}); s.commit()
    assert first is not None
    assert store.save_permission_backup(s, C.GROUP_ID, 7, {"can_send_messages": False}) is None  # the locked state is never the "original"
    pending = store.pending_restores(s)
    assert [b.original_permissions for b in pending] == [{"can_send_messages": True}]
    store.mark_restored(s, first.id); s.commit()
    assert store.pending_restores(s) == []
    assert store.save_permission_backup(s, C.GROUP_ID, 8, {"can_send_messages": True}) is not None   # a new lock may save again


def test_startup_recovery_restores_and_alerts_on_failure(factory, monkeypatch):
    import app.cm.startup as startup
    monkeypatch.setattr(startup, "sync_session", lambda: _ctx(factory))
    with factory() as s:
        store.save_permission_backup(s, C.GROUP_ID, None, {"can_send_messages": True}); s.commit()

    class Ok:
        calls = []
        async def set_chat_permissions(self, chat_id, permissions):
            self.calls.append((chat_id, permissions))

    class Down:
        async def set_chat_permissions(self, chat_id, permissions):
            raise RuntimeError("chat not found")

    res = asyncio.run(startup._restore(Down()))
    assert res == {"permissions_restored": 0}
    with factory() as s:
        assert s.scalar(select(CmAlert).where(CmAlert.type == "restore_failed")).severity == "critical"
        assert len(store.pending_restores(s)) == 1                                              # still locked, still pending
    ok = Ok()
    assert asyncio.run(startup._restore(ok)) == {"permissions_restored": 1} and ok.calls == [(C.GROUP_ID, {"can_send_messages": True})]
    with factory() as s:
        assert store.pending_restores(s) == []


class _ctx:
    def __init__(self, factory):
        self.s = factory()
    def __enter__(self):
        return self.s
    def __exit__(self, et, ev, tb):
        self.s.commit() if et is None else self.s.rollback()
        self.s.close()


def test_overview_counts(s):
    store.seed_chats(s); s.commit()
    c = store.counts(s)
    assert c["chats_total"] == 2 and c["chats_without_timezone"] == 2 and c["jobs_dead"] == 0 and c["locked_chats"] == 0
