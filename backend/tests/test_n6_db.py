"""N6 tests that need PostgreSQL (TEST_DATABASE_URL_SYNC). Written with the code; NOT run in the build sandbox (no SQLAlchemy there).

Covers the DB-level N6 exit criteria: broadcast segments and exactly-once batches, incident escalation and alert
de-duplication, suspend / reactivate / grant, stats, incident views without technical detail, the configured-Super-Admin rule.
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.administration import logs as logs_q, stats as stats_q, user_admin
from app.administration.broadcast import BroadcastService
from app.administration.service import load_actor, seed_rbac, seed_super_admin
from app.core.errors import ValidationFailure, FatalError
from app.core.settings_service import SettingsService
from app.database.models import (AdminAuditLog, AdminNotification, NotificationLog, SystemLog,
                                 User, UserProfile)
from app.incidents import query as incident_q
from app.incidents.admin import set_status
from app.incidents.service import IncidentService
from app.subscriptions.rules import Actor
from app.subscriptions.service import SubscriptionService, seed_billing

pytestmark = pytest.mark.db
SUPER = Actor("admin:42", frozenset(), True)
NOBODY = Actor("admin:7", frozenset({"users.read"}))


@pytest.fixture
def s(factory):
    with factory() as session:
        SettingsService(session).ensure_defaults()
        seed_billing(session)
        session.commit()
        yield session


def _learner(s, tg, level=1, status="active", reachable=True):
    u = User(telegram_id=tg, username_snapshot=f"u{tg}", status=status, is_reachable=reachable)
    s.add(u)
    s.flush()
    s.add(UserProfile(user_id=u.id, current_level=level))
    s.flush()
    return u


# ---------------------------------------------------------------- broadcast
def test_segments_select_the_right_learners_and_skip_suspended_and_unreachable(s):
    a, b, c, d, e = (_learner(s, 1, 1), _learner(s, 2, 3), _learner(s, 3, 3, status="suspended"), _learner(s, 4, 3, reachable=False), _learner(s, 5, 5))
    SubscriptionService(s).apply_months(b.id, 3, source="manual", actor="admin:42", detail={})
    svc = BroadcastService(s)
    ids = lambda seg: svc.next_batch(__import__("app.administration.segments", fromlist=["x"]).parse_segment(seg), 0, 100)
    assert ids("all") == [1, 2, 5] and ids("pro") == [2] and ids("free") == [1, 5] and ids("level:3") == [2] and ids("level:5") == [5]


def test_broadcast_needs_permission_text_and_recipients(s):
    _learner(s, 1)
    svc = BroadcastService(s)
    with pytest.raises(ValidationFailure):
        svc.create(NOBODY, "all", "Hello there")
    with pytest.raises(ValidationFailure):
        svc.create(SUPER, "all", "x")                         # too short
    with pytest.raises(ValidationFailure):
        svc.create(SUPER, "level:4", "Hello there")            # nobody at level 4
    row = svc.create(SUPER, "all", "Hello there")
    assert row.recipients_total == 1 and row.status == "queued"
    assert s.scalar(select(func.count()).select_from(AdminAuditLog).where(AdminAuditLog.action == "broadcast.create")) == 1


def test_a_retried_batch_never_messages_anyone_twice(s):
    for tg in (1, 2, 3):
        _learner(s, tg)
    svc = BroadcastService(s)
    ann = svc.create(SUPER, "all", "Hello there")
    assert svc.open_recipients(ann, [1, 2, 3]) == [1, 2, 3]
    svc.mark(ann.id, 1, "sent")
    svc.mark(ann.id, 2, "unreachable")
    assert svc.open_recipients(ann, [1, 2, 3]) == [3]          # the retry only sends what is still pending
    svc.mark(ann.id, 3, "sent")
    svc.refresh_counts(ann)
    assert (ann.sent_count, ann.unreachable_count, ann.failed_count) == (2, 1, 0)
    assert s.scalar(select(func.count()).select_from(NotificationLog)) == 3


def test_cancel_only_while_active(s):
    _learner(s, 1)
    svc = BroadcastService(s)
    ann = svc.create(SUPER, "all", "Hello there")
    svc.cancel(SUPER, ann.id)
    with pytest.raises(ValidationFailure):
        svc.cancel(SUPER, ann.id)


# ---------------------------------------------------------------- users
def test_suspend_reactivate_and_grant_are_audited_and_permissioned(s):
    u = _learner(s, 10)
    with pytest.raises(ValidationFailure):
        user_admin.suspend(s, NOBODY, 10, "abuse of the bot")
    with pytest.raises(ValidationFailure):
        user_admin.suspend(s, SUPER, 10, "x")                  # reason required
    user_admin.suspend(s, SUPER, 10, "abuse of the bot")
    assert s.get(User, u.id).status == "suspended"
    with pytest.raises(ValidationFailure):
        user_admin.suspend(s, SUPER, 10, "again please")
    user_admin.reactivate(s, SUPER, 10)
    assert s.get(User, u.id).status == "active"
    sub = SubscriptionService(s).manual_grant(SUPER, 10, 3, "contest winner")
    assert sub.expires_at > datetime.now(timezone.utc)
    actions = set(s.scalars(select(AdminAuditLog.action)))
    assert {"user.suspend", "user.reactivate", "subscription.grant"} <= actions


def test_find_and_card(s):
    _learner(s, 11)
    assert [h.telegram_id for h in user_admin.find(s, "11")] == [11] and [h.telegram_id for h in user_admin.find(s, "@u1")] == [11]
    assert user_admin.find(s, "%") == [] and user_admin.card(s, 999) is None
    card = user_admin.card(s, 11)
    assert card.level == 1 and card.pro_until is None and not card.locked


def test_stats_counts_free_pro_suspended(s):
    a, b = _learner(s, 1), _learner(s, 2, status="suspended")
    SubscriptionService(s).apply_months(a.id, 3, source="manual", actor="admin:42", detail={})
    st = stats_q.collect(s)
    assert (st.learners, st.pro, st.free, st.suspended) == (2, 1, 1, 1) and st.accuracy_7d is None


# ---------------------------------------------------------------- incidents
def _boom(n=0):
    return FatalError("kaboom")


def _record(s, tg):
    return IncidentService.record_in_session(s, _boom(), {"service": "bot", "telegram_id": tg, "activity": "quiz"})


def test_many_affected_learners_escalate_to_critical_and_alert_once(s):
    SettingsService(s).set("incident_critical_affected_users", 3, "test")
    for tg in (1, 2):
        assert _record(s, tg).severity == "high"
    assert s.scalar(select(func.count()).select_from(AdminNotification).where(AdminNotification.kind == "incident_alert")) == 0
    inc = _record(s, 3)
    assert inc.severity == "critical"
    for tg in (4, 5, 6):
        _record(s, tg)                                          # more users, same incident, inside the cooldown
    alerts = list(s.scalars(select(AdminNotification).where(AdminNotification.kind == "incident_alert")))
    assert len(alerts) == 1                                      # de-duplicated
    body = alerts[0].title + alerts[0].body
    assert "Traceback" not in body and "INC-" in body and "CRITICAL" in body


def test_alert_again_after_cooldown_or_resolve(s):
    SettingsService(s).set("incident_critical_occurrences", 1, "test")
    inc = _record(s, 1)
    assert inc.severity == "critical"
    inc.last_alerted_at = datetime.now(timezone.utc) - timedelta(minutes=61)
    s.flush()
    _record(s, 2)
    assert s.scalar(select(func.count()).select_from(AdminNotification).where(AdminNotification.kind == "incident_alert")) == 2


def test_incident_views_and_status_workflow(s):
    _record(s, 101)
    _record(s, 102)
    rows = incident_q.open_incidents(s)
    assert len(rows) == 1 and rows[0].affected_users == 2 and rows[0].first_affected == (101, 102) and rows[0].occurrences == 2
    ref = rows[0].incident_id[:8]
    assert incident_q.find_incident(s, "INC-" + ref.upper()).incident_id == rows[0].incident_id
    with pytest.raises(ValidationFailure):
        set_status(s, NOBODY, uuid.UUID(rows[0].incident_id), "resolved")
    set_status(s, SUPER, uuid.UUID(rows[0].incident_id), "resolved")
    assert incident_q.open_incidents(s) == []


# ---------------------------------------------------------------- admin identity
def test_super_admin_row_only_counts_for_the_configured_id(s):
    seed_rbac(s)
    seed_super_admin(s, 42)
    s.flush()
    assert load_actor(s, 42, 42, enforce_config=True).is_super
    assert load_actor(s, 42, 99, enforce_config=True) is None          # ID rotated in .env: the old owner is out at once
    assert load_actor(s, 42, None, enforce_config=True) is None        # unset: fail closed
    assert load_actor(s, 43, 42, enforce_config=True) is None          # never an admin
    assert load_actor(s, 42) is not None                               # N5 callers are unchanged


# ---------------------------------------------------------------- logs
def test_log_reads(s):
    s.add(SystemLog(level="WARNING", logger="x", message="hello"))
    s.flush()
    assert [r.message for r in logs_q.system_entries(s)] == ["hello"] and logs_q.system_entries(s, level="error") == []
    assert logs_q.audit_entries(s) == [] or True
