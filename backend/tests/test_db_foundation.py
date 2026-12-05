import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.administration.audit import audit
from app.core.correlation import set_correlation_id
from app.core.errors import ValidationFailure
from app.core.settings_service import SettingsService
from app.database.models import (AdminAuditLog, Incident, IncidentAffectedUser, IncidentEvent, SettingHistory)
from app.incidents.service import IncidentService

pytestmark = pytest.mark.db


def _boom(n):
    raise RuntimeError(f"db exploded for user {n} password=hunter2")


def test_same_exception_twice_one_incident_two_events(factory):
    for n in (1, 2):
        try:
            _boom(n)
        except RuntimeError as e:
            IncidentService.record(e, {"service": "api"}, session_factory=factory)
    with factory() as s:
        assert s.scalar(select(func.count()).select_from(Incident)) == 1
        assert s.scalar(select(func.count()).select_from(IncidentEvent)) == 2
        inc = s.scalar(select(Incident))
        assert inc.occurrence_count == 2


def test_incident_event_is_redacted_and_carries_correlation_id(factory):
    cid = set_correlation_id("cid-abc")
    try:
        _boom(3)
    except RuntimeError as e:
        IncidentService.record(e, {"service": "api", "password": "pw1"}, session_factory=factory)
    with factory() as s:
        ev = s.scalar(select(IncidentEvent))
        assert ev.correlation_id == cid
        assert "hunter2" not in ev.message + ev.traceback and ev.context["password"] == "[REDACTED]"


def test_user_facing_errors_create_no_incident(factory):
    assert IncidentService.record(ValidationFailure("bad input"), {}, session_factory=factory) is None
    with factory() as s:
        assert s.scalar(select(func.count()).select_from(Incident)) == 0


def test_affected_user_recorded_once(factory):
    for _ in range(2):
        try:
            _boom(9)
        except RuntimeError as e:
            IncidentService.record(e, {"service": "bot", "telegram_id": 555, "activity": "quiz"}, session_factory=factory)
    with factory() as s:
        assert s.scalar(select(func.count()).select_from(IncidentAffectedUser)) == 1


def test_audit_writes_before_after_and_is_append_only(factory):
    with factory() as s:
        audit(s, "admin:1", "settings.change", "k", {"v": 1}, {"v": 2, "token": "abc"})
        s.commit()
    with factory() as s:
        row = s.scalar(select(AdminAuditLog))
        assert row.before == {"v": 1} and row.after["token"] == "[REDACTED]"
    for stmt in ("UPDATE admin_audit_logs SET actor='x'", "DELETE FROM admin_audit_logs", "TRUNCATE admin_audit_logs"):
        with factory() as s:
            with pytest.raises(DBAPIError):
                s.execute(text(stmt))
                s.commit()


def test_settings_change_creates_history_and_audit(factory):
    with factory() as s:
        svc = SettingsService(s)
        svc.ensure_defaults()
        assert svc.get("free_content_cap_level") == 4
        svc.set("free_content_cap_level", 5, "admin:1")
        s.commit()
    with factory() as s:
        hist = s.scalars(select(SettingHistory)).all()
        assert len(hist) == 1 and hist[0].version == 2 and hist[0].new_value == {"v": 5}
        assert SettingsService(s).get("free_content_cap_level") == 5


def test_settings_reject_wrong_type_and_unknown_key(factory):
    with factory() as s:
        svc = SettingsService(s)
        svc.ensure_defaults()
        with pytest.raises(ValidationFailure):
            svc.set("free_content_cap_level", "five", "admin:1")
        with pytest.raises(ValidationFailure):
            svc.set("free_content_cap_level", True, "admin:1")
        with pytest.raises(ValidationFailure):
            svc.set("no_such_key", 1, "admin:1")


def test_super_admin_seed_is_idempotent_and_has_all_permissions(factory):
    from app.administration.permissions import PERMISSIONS
    from app.administration.service import admin_has_permission, seed_super_admin

    with factory() as s:
        seed_super_admin(s, 42)
        seed_super_admin(s, 42)
        s.commit()
        assert all(admin_has_permission(s, 42, p) for p in PERMISSIONS)
        assert not admin_has_permission(s, 43, "settings.read")


def test_separation_of_duties_default_roles():
    from app.administration.permissions import DEFAULT_ROLES, SUPER_ADMIN_ROLE

    for role, perms in DEFAULT_ROLES.items():
        if role != SUPER_ADMIN_ROLE:
            assert not ({"payments.verify", "codes.issue"} <= set(perms))
