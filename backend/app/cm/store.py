"""SQL side of Phase 0 (synchronous SQLAlchemy, same style as the rest of the backend). The decisions live in the
pure modules next to this one; this file only reads and writes rows."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.administration.audit import audit
from app.administration.notifications import AdminNotificationService
from app.cm import alerts as alert_rules
from app.cm import constants as C
from app.cm import recovery, roles
from app.cm import settings_layers as layers
from app.cm import updates as update_rules
from app.cm.jobs import Job
from app.core.config import get_settings
from app.core.errors import ValidationFailure
from app.database.models import (CmActivity, CmAdmin, CmAlert, CmChat, CmDeadJob, CmJob, CmPermissionBackup, CmSetting,
                                 CmUpdateSeen)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# ================================================================ duplicate updates
def claim_update(session: Session, bot: str, update_id: int, now: datetime | None = None) -> bool:
    """True when this delivery should be processed. One atomic statement: a repeated update_id is ignored, and an
    update whose earlier processing never finished (older than PROCESSING_SECONDS) is handed out again."""
    now = now or now_utc()
    stale = now - timedelta(seconds=update_rules.PROCESSING_SECONDS)
    stmt = pg_insert(CmUpdateSeen).values(bot=bot, update_id=update_id, received_at=now)
    stmt = stmt.on_conflict_do_update(
        index_elements=[CmUpdateSeen.bot, CmUpdateSeen.update_id], set_={"received_at": now},
        where=(CmUpdateSeen.completed_at.is_(None)) & (CmUpdateSeen.received_at <= stale),
    ).returning(CmUpdateSeen.update_id)
    return session.execute(stmt).first() is not None


def complete_update(session: Session, bot: str, update_id: int) -> None:
    session.execute(update(CmUpdateSeen).where(CmUpdateSeen.bot == bot, CmUpdateSeen.update_id == update_id)
                    .values(completed_at=now_utc()))


def release_update(session: Session, bot: str, update_id: int) -> None:
    """Processing failed: let Telegram's retry through."""
    session.execute(delete(CmUpdateSeen).where(CmUpdateSeen.bot == bot, CmUpdateSeen.update_id == update_id,
                                               CmUpdateSeen.completed_at.is_(None)))


def purge_updates(session: Session, now: datetime | None = None) -> int:
    cutoff = (now or now_utc()) - timedelta(days=update_rules.RETENTION_DAYS)
    return session.execute(delete(CmUpdateSeen).where(CmUpdateSeen.received_at < cutoff)).rowcount or 0


# ================================================================ jobs
def _job(row: CmJob) -> Job:
    return Job(id=row.job_id, idempotency_key=row.idempotency_key, kind=row.kind, payload=dict(row.payload or {}),
               chat_id=row.chat_id, run_at=row.run_at, status=row.status, attempts=row.attempts,
               last_error=row.last_error, locked_at=row.locked_at, deferrals=row.deferrals)


class SqlJobStore:
    def __init__(self, session: Session):
        self.s = session

    def enqueue(self, key, kind, payload, chat_id, run_at):
        stmt = (pg_insert(CmJob).values(idempotency_key=key, kind=kind, payload=payload, chat_id=chat_id, run_at=run_at)
                .on_conflict_do_nothing(index_elements=[CmJob.idempotency_key]).returning(CmJob.job_id))
        created = self.s.execute(stmt).first() is not None
        row = self.s.scalar(select(CmJob).where(CmJob.idempotency_key == key))
        return _job(row), created

    def claim_due(self, now, limit):
        rows = list(self.s.scalars(select(CmJob).where(CmJob.status.in_(("pending", "retry")), CmJob.run_at <= now)
                                   .order_by(CmJob.run_at, CmJob.job_id).limit(limit).with_for_update(skip_locked=True)))
        for r in rows:
            r.status, r.attempts, r.locked_at = "running", r.attempts + 1, now
        self.s.commit()                       # the claim is durable before the handler runs, so a crash leaves 'running'
        return [_job(r) for r in rows]

    def save(self, job: Job) -> None:
        self.s.execute(update(CmJob).where(CmJob.job_id == job.id).values(
            status=job.status, attempts=job.attempts, last_error=job.last_error, locked_at=job.locked_at, run_at=job.run_at,
            deferrals=job.deferrals))
        self.s.commit()

    def stuck(self, now, lease):
        rows = self.s.scalars(select(CmJob).where(CmJob.status == "running", CmJob.locked_at <= now - lease).with_for_update(skip_locked=True))
        return [_job(r) for r in rows]

    def add_dead(self, job: Job, reason: str, now: datetime) -> None:
        self.s.add(CmDeadJob(job_id=job.id, reason=reason[:1000], failed_at=now))
        self.s.commit()


# ================================================================ alerts
def raise_alert(session: Session, severity: str, type_: str, chat_id: int | None, message: str,
                now: datetime | None = None) -> CmAlert:
    """Create an alert, or group a repeat into the open one. Warning and critical alerts also go to the Owner."""
    alert_rules.validate(severity, type_, message)
    now = now or now_utc()
    row = session.scalar(select(CmAlert).where(CmAlert.type == type_, CmAlert.chat_id.is_(None) if chat_id is None else CmAlert.chat_id == chat_id,
                                               CmAlert.status != "resolved").with_for_update())
    created, old = row is None, None
    if row is None:
        row = CmAlert(severity=severity, type=type_, chat_id=chat_id, message=message[:1000], created_at=now, last_seen_at=now)
        session.add(row)
    else:
        old = row.severity
        row.occurrences += 1
        row.last_seen_at = now
        row.message = message[:1000]
        row.severity = alert_rules.merged_severity(row.severity, severity)
    session.flush()                                   # the row needs its id before the notification can point at it
    if alert_rules.should_notify_owner(created, old, row.severity, row.last_notified_at, now):
        row.last_notified_at = now
        AdminNotificationService(session).create(
            "cm_alert", f"{row.severity.upper()}: {type_.replace('_', ' ')}", row.message[:500], "cm_alert", str(row.id))
        session.flush()
    return row


def alert_action(session: Session, actor: str, role: str, alert_id: int, action: str, note: str = "") -> None:
    roles.require(role, "alerts.manage")
    row = session.get(CmAlert, alert_id, with_for_update=True)
    if row is None:
        raise ValidationFailure("That alert no longer exists.")
    before = {"status": row.status, "notes": row.notes}
    if action == "acknowledge" and row.status == "open":
        row.status, row.acknowledged_by = "acknowledged", actor
    elif action == "resolve" and row.status != "resolved":
        row.status, row.resolved_at = "resolved", now_utc()
    elif action == "note":
        if not note.strip():
            raise ValidationFailure("Write a note first.")
        row.notes = (row.notes + "\n" if row.notes else "") + f"{now_utc():%Y-%m-%d %H:%M} {actor}: {note.strip()[:500]}"
    else:
        raise ValidationFailure("That alert is already in that state.")
    audit(session, actor, f"cm.alert.{action}", f"alert:{alert_id}", before, {"status": row.status, "notes": row.notes})


# ================================================================ chats
def seed_chats(session: Session) -> None:
    """Register the channel and the group of section 0 on first run. Idempotent and never overwrites an edit."""
    s = get_settings()
    wanted = [(s.cm_channel_id, "channel", C.CHANNEL_USERNAME), (s.cm_group_id, "supergroup", C.GROUP_USERNAME)]
    for chat_id, type_, username in wanted:
        stmt = pg_insert(CmChat).values(chat_id=chat_id, type=type_, username=username, title=C.TITLE,
                                        timezone=None, created_at=now_utc()).on_conflict_do_nothing(index_elements=[CmChat.chat_id])
        if session.execute(stmt).rowcount:
            log_activity(session, chat_id, "chat.registered", {"type": type_})
            audit(session, "system", "cm.chat.register", f"chat:{chat_id}", None, {"type": type_, "username": username})


def set_chat_timezone(session: Session, actor: str, role: str, chat_id: int, tz: str) -> None:
    roles.require(role, "schedule.manage")
    if not layers.valid_timezone(tz):
        raise ValidationFailure("That is not a valid timezone. Use a name such as Africa/Lagos.")
    chat = session.get(CmChat, chat_id, with_for_update=True)
    if chat is None:
        raise ValidationFailure("That chat is not registered.")
    before = chat.timezone
    chat.timezone = tz
    audit(session, actor, "cm.chat.timezone", f"chat:{chat_id}", {"timezone": before}, {"timezone": tz})


def log_activity(session: Session, chat_id: int | None, event: str, detail: dict | None = None) -> None:
    session.add(CmActivity(chat_id=chat_id, event=event[:80], detail=detail))


# ================================================================ settings
def all_rows(session: Session) -> list[layers.SettingRow]:
    return [layers.SettingRow(r.scope, r.key, r.value.get("v"), r.is_override, r.expires_at) for r in session.scalars(select(CmSetting))]


def effective(session: Session, chat_id: int | None, now: datetime | None = None) -> dict[str, Any]:
    return layers.resolve_all(chat_id, all_rows(session), now or now_utc())


def set_setting(session: Session, actor: str, role: str, key: str, raw: Any, chat_id: int | None = None,
                override: bool = False, expires_at: datetime | None = None) -> Any:
    """Validate, store and audit one setting. Global writes need the Owner; chat writes need schedule or override rights."""
    if key not in layers.VALIDATORS:
        raise ValidationFailure("That setting does not exist.")
    roles.require(role, "override.apply" if override else ("settings.global.write" if chat_id is None else "schedule.manage"))
    try:
        value = layers.VALIDATORS[key](raw)
    except ValueError as exc:
        raise ValidationFailure(str(exc)) from None
    scope = C.GLOBAL_SCOPE if chat_id is None else str(chat_id)
    row = session.scalar(select(CmSetting).where(CmSetting.scope == scope, CmSetting.key == key,
                                                 CmSetting.is_override.is_(override)).with_for_update())
    before = {"value": row.value.get("v")} if row else None
    if row is None:
        row = CmSetting(scope=scope, key=key, value={"v": value}, is_override=override, expires_at=expires_at, updated_by=actor)
        session.add(row)
    else:
        row.value, row.expires_at, row.updated_by, row.updated_at = {"v": value}, expires_at, actor, now_utc()
    audit(session, actor, "cm.setting.set", f"{scope}:{key}{' (override)' if override else ''}", before, {"value": value})
    return value


def clear_setting(session: Session, actor: str, role: str, key: str, chat_id: int | None, override: bool) -> None:
    roles.require(role, "override.apply" if override else ("settings.global.write" if chat_id is None else "schedule.manage"))
    scope = C.GLOBAL_SCOPE if chat_id is None else str(chat_id)
    row = session.scalar(select(CmSetting).where(CmSetting.scope == scope, CmSetting.key == key,
                                                 CmSetting.is_override.is_(override)).with_for_update())
    if row:
        audit(session, actor, "cm.setting.clear", f"{scope}:{key}", {"value": row.value.get("v")}, None)
        session.delete(row)


# ================================================================ admins and roles
def role_for(session: Session, *, telegram_id: int | None = None, web_username: str | None = None, is_super: bool = False) -> str | None:
    """Owner for the Super Admin (the configured Telegram ID, or the super-admin web login); otherwise the cm_admins row."""
    if is_super:
        return C.OWNER
    if telegram_id is not None:
        from app.administration.owner import resolve_owner_id      # the configured ID, else the ID bound from OWNER_TELEGRAM_USERNAME

        if telegram_id == resolve_owner_id(session):
            return C.OWNER
    cond = CmAdmin.telegram_id == telegram_id if telegram_id is not None else CmAdmin.web_username == web_username
    row = session.scalar(select(CmAdmin).where(cond, CmAdmin.is_active.is_(True)))
    return row.role if row else None


def set_admin(session: Session, actor: str, role: str, name: str, new_role: str, telegram_id: int | None, web_username: str | None) -> None:
    roles.require(role, "admins.manage")
    if new_role not in C.ROLES:
        raise ValidationFailure("Choose Owner, Editor or Moderator.")
    if telegram_id is None and not web_username:
        raise ValidationFailure("Give a Telegram ID or a web username.")
    cond = CmAdmin.telegram_id == telegram_id if telegram_id is not None else CmAdmin.web_username == web_username
    row = session.scalar(select(CmAdmin).where(cond).with_for_update())
    before = {"role": row.role, "active": row.is_active} if row else None
    if row is None:
        row = CmAdmin(name=name[:120] or "Admin", role=new_role, telegram_id=telegram_id, web_username=web_username)
        session.add(row)
    else:
        row.role, row.is_active, row.name = new_role, True, name[:120] or row.name
    audit(session, actor, "cm.admin.set", f"admin:{telegram_id or web_username}", before, {"role": new_role})


def deactivate_admin(session: Session, actor: str, role: str, admin_id: int) -> None:
    roles.require(role, "admins.manage")
    row = session.get(CmAdmin, admin_id, with_for_update=True)
    if row and row.is_active:
        row.is_active = False
        audit(session, actor, "cm.admin.deactivate", f"admin:{admin_id}", {"role": row.role}, {"active": False})


# ================================================================ permission backups and recovery
def save_permission_backup(session: Session, chat_id: int, session_id: int | None, permissions: dict) -> CmPermissionBackup | None:
    """Called before any lock. Returns None (and saves nothing) if the chat already has an unrestored backup."""
    open_ = list(session.scalars(select(CmPermissionBackup).where(CmPermissionBackup.chat_id == chat_id,
                                                                  CmPermissionBackup.restored_at.is_(None))))
    if not recovery.may_save_backup([_backup(b) for b in open_]):
        return None
    row = CmPermissionBackup(chat_id=chat_id, session_id=session_id, original_permissions=permissions)
    session.add(row)
    session.flush()
    return row


def _backup(b: CmPermissionBackup) -> recovery.Backup:
    return recovery.Backup(b.id, b.chat_id, b.session_id, dict(b.original_permissions), b.saved_at, b.restored_at)


def pending_restores(session: Session) -> list[recovery.Backup]:
    rows = session.scalars(select(CmPermissionBackup).where(CmPermissionBackup.restored_at.is_(None)))
    return recovery.backups_to_restore([_backup(b) for b in rows], recovery.active_session_ids())


def mark_restored(session: Session, backup_id: int, reason: str = "restored on startup") -> None:
    now = now_utc()
    session.execute(update(CmPermissionBackup).where(CmPermissionBackup.id == backup_id).values(restored_at=now))
    from app.database.models.cm_class_models import CmLockState                 # Phase 4: the lock record closes with its backup, in the same transaction
    session.execute(update(CmLockState).where(CmLockState.backup_id == backup_id, CmLockState.unlocked_at.is_(None))
                    .values(status="unlocked", unlocked_at=now, unlock_reason=reason[:300]))


def request_unlock(session: Session, chat_id: int, actor: str, reason: str) -> bool:
    """Queue a worker job that restores the group's permissions (the dashboard has no Telegram connection). False if nothing is locked."""
    if not session.scalar(select(func.count()).select_from(CmPermissionBackup).where(CmPermissionBackup.chat_id == chat_id, CmPermissionBackup.restored_at.is_(None))):
        return False
    now = now_utc()
    SqlJobStore(session).enqueue(f"{chat_id}:{now:%Y-%m-%d}:unlock.now.{int(now.timestamp())}", "unlock.session", {"actor": actor, "reason": reason}, chat_id, now)
    return True


# ================================================================ overview numbers
def counts(session: Session) -> dict[str, int]:
    def n(stmt):
        return session.scalar(stmt) or 0
    return {
        "chats_total": n(select(func.count()).select_from(CmChat)),
        "chats_without_timezone": n(select(func.count()).select_from(CmChat).where(CmChat.timezone.is_(None), CmChat.status == "active")),
        "chats_not_active": n(select(func.count()).select_from(CmChat).where(CmChat.status.not_in(("active", "disconnected")))),   # a group an admin disconnected on purpose is not a fault
        "jobs_retrying": n(select(func.count()).select_from(CmJob).where(CmJob.status == "retry")),
        "jobs_dead": n(select(func.count()).select_from(CmJob).where(CmJob.status == "dead")),
        "jobs_stuck": n(select(func.count()).select_from(CmJob).where(CmJob.status == "running", CmJob.locked_at <= now_utc() - timedelta(seconds=C.JOB_LEASE_SECONDS))),
        "alerts_critical": n(select(func.count()).select_from(CmAlert).where(CmAlert.status == "open", CmAlert.severity == "critical")),
        "alerts_warning": n(select(func.count()).select_from(CmAlert).where(CmAlert.status == "open", CmAlert.severity == "warning")),
        "locked_chats": n(select(func.count()).select_from(CmPermissionBackup).where(CmPermissionBackup.restored_at.is_(None))),
        "updates_last_hour": n(select(func.count()).select_from(text("cm_updates_seen")).where(text("received_at > now() - interval '1 hour'"))),
    }
