"""Read side of /logs: audit entries, persisted warnings, dead-letter jobs. Everything shown is redacted at write time."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import AdminAuditLog, DeadLetterJob, SystemLog

MAX_ROWS = 15


def audit_entries(session: Session, limit: int = 12, action_prefix: str | None = None) -> list[AdminAuditLog]:
    q = select(AdminAuditLog).order_by(AdminAuditLog.occurred_at.desc()).limit(max(1, min(limit, MAX_ROWS)))
    if action_prefix:
        like = action_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        q = q.where(AdminAuditLog.action.ilike(f"{like}%", escape="\\"))
    return list(session.scalars(q))


def system_entries(session: Session, limit: int = 12, level: str | None = None) -> list[SystemLog]:
    q = select(SystemLog).order_by(SystemLog.logged_at.desc()).limit(max(1, min(limit, MAX_ROWS)))
    if level:
        q = q.where(SystemLog.level == level.upper())
    return list(session.scalars(q))


def dead_letters(session: Session, limit: int = 10) -> list[DeadLetterJob]:
    return list(session.scalars(select(DeadLetterJob).order_by(DeadLetterJob.created_at.desc()).limit(max(1, min(limit, MAX_ROWS)))))
