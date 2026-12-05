"""Phase 2 tests that need PostgreSQL (TEST_DATABASE_URL_SYNC). Written with the code; NOT run in the build sandbox (no
SQLAlchemy or Postgres there), so run them in CI before relying on the SQL layer: `pytest -m db tests/test_cm2_db.py`.
The flow is covered without a database in test_cm2_pure.py; these check that SqlGroupRepo and the Groups operations do the
same thing on real rows (atomic welcome claim, registration, disconnect cancelling jobs, rollback of a bad schedule)."""
import asyncio
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.cm import constants as C
from app.cm import group_flow as flow
from app.cm import group_rules as rules
from app.cm import group_store as gs
from app.cm import jobs, store
from app.core.errors import ValidationFailure
from app.database.models import AdminAuditLog, CmAlert, CmChat, CmGroupSettings, CmJob, CmPermissionBackup
from tests.test_cm2_pure import FakeGw, join

pytestmark = pytest.mark.db
OWNER, EDITOR, MOD = C.OWNER, C.EDITOR, C.MODERATOR
NOW = datetime(2026, 11, 7, 8, 0, tzinfo=timezone.utc)
G = C.GROUP_ID


@pytest.fixture
def s(factory):
    with factory() as session:
        store.seed_chats(session)
        gs.seed_group_settings(session)
        session.commit()
        yield session
        session.rollback()


def test_seed_gives_the_group_a_settings_row_with_management_on_and_not_ready(s):
    row = s.get(CmGroupSettings, G)
    assert row.active and not row.ready and row.state == "unknown" and row.restriction_enabled


def test_adding_the_bot_to_a_new_group_registers_it_and_sends_exactly_one_welcome(s):
    gw = FakeGw()
    repo = gs.SqlGroupRepo(s)
    repo.is_admin_user = lambda _id: True
    asyncio.run(flow.on_membership(repo, gw, join(chat=-1009), NOW))
    asyncio.run(flow.on_membership(repo, gw, join(chat=-1009), NOW))
    asyncio.run(flow.on_membership(repo, gw, join("administrator", "left", chat=-1009), NOW))
    asyncio.run(flow.on_membership(repo, gw, join("left", "administrator", chat=-1009), NOW))
    chat = s.get(CmChat, -1009)
    assert chat.status == "active" and chat.welcome_sent and s.get(CmGroupSettings, -1009).ready
    assert len([t for _, t in gw.sent if t.startswith("<b>Welcome")]) == 1


def test_the_welcome_claim_is_atomic(s):
    repo = gs.SqlGroupRepo(s)
    assert repo.claim_welcome(G, False) is True
    assert repo.claim_welcome(G, False) is False
    repo.release_welcome(G)
    assert repo.claim_welcome(G, False) is True and repo.claim_welcome(G, True) is True


def test_disconnect_cancels_waiting_jobs_closes_the_gate_and_is_audited(s):
    st = store.SqlJobStore(s)
    st.enqueue(f"{G}:2026-11-08:class.start", "class.start", {}, G, NOW)
    st.enqueue(f"{G}:2026-11-08:group.check.09", flow.KIND_PREFLIGHT, {}, G, NOW)
    s.commit()
    assert gs.disconnect(s, "web:mod", MOD, G) == 2
    assert {j.status for j in s.scalars(select(CmJob).where(CmJob.chat_id == G))} == {"cancelled"}
    assert s.get(CmChat, G).status == "disconnected"
    assert flow.job_gate(gs.SqlGroupRepo(s).group)(jobs.Job(1, "k", "class.start", {}, G)) is not None
    assert any(a.action == "cm.group.disconnect" for a in s.scalars(select(AdminAuditLog)))
    with pytest.raises(ValidationFailure):
        gs.disconnect(s, "web:mod", MOD, G)
    gs.reconnect(s, "web:mod", MOD, G)
    assert s.get(CmChat, G).status == "active" and not s.get(CmGroupSettings, G).ready


def test_a_locked_group_cannot_be_disconnected(s):
    s.add(CmPermissionBackup(chat_id=G, original_permissions={"can_send_messages": True}))
    s.flush()
    with pytest.raises(ValidationFailure, match="Unlock"):
        gs.disconnect(s, "web:mod", MOD, G)


def test_roles_are_enforced(s):
    with pytest.raises(ValidationFailure):
        gs.disconnect(s, "web:ed", EDITOR, G)
    with pytest.raises(ValidationFailure):
        gs.set_welcome_text(s, "web:mod", MOD, G, "Messages are analysed to improve the lessons.")      # content.manage: Owner and Editor
    gs.set_welcome_text(s, "web:ed", EDITOR, G, "Messages are analysed to improve the lessons.")
    with pytest.raises(ValidationFailure, match="analysed"):
        gs.set_welcome_text(s, "web:ed", EDITOR, G, "Hello everyone")


def test_a_per_group_schedule_is_saved_for_that_group_only_and_a_bad_order_is_refused(s):
    assert gs.set_group_setting(s, "web:ed", EDITOR, G, "schedule.group.class_start", "08:30") == "08:30"
    assert store.effective(s, G)["schedule.group.class_start"] == "08:30"
    assert store.effective(s, C.CHANNEL_ID)["schedule.group.class_start"] == "07:00"
    with pytest.raises(ValidationFailure, match="earlier"):
        gs.set_group_setting(s, "web:ed", EDITOR, G, "schedule.group.class_start", "06:30")        # before the 06:45 reminder


def test_activate_queues_a_check_and_the_welcome(s):
    gs.set_active(s, "web:mod", MOD, G, False)
    gs.set_active(s, "web:mod", MOD, G, True)
    kinds = {j.kind for j in s.scalars(select(CmJob).where(CmJob.chat_id == G))}
    assert {flow.KIND_PREFLIGHT, flow.KIND_WELCOME} <= kinds
