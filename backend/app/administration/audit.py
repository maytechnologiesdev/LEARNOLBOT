"""Append-only audit log. The only write path is audit(); the DB trigger blocks UPDATE/DELETE."""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.correlation import get_correlation_id
from app.core.redaction import redact
from app.database.models import AdminAuditLog


def audit(session: Session, actor: str, action: str, target: str = "",
          before: dict | None = None, after: dict | None = None) -> AdminAuditLog:
    """Record a privileged action with before/after values (redacted). Joins the caller's transaction."""
    row = AdminAuditLog(
        actor=actor, action=action, target=target,
        before=redact(before) if before is not None else None,
        after=redact(after) if after is not None else None,
        correlation_id=get_correlation_id(),
    )
    session.add(row)
    session.flush()
    return row


async def audit_async(async_session, actor: str, action: str, target: str = "",
                      before: dict | None = None, after: dict | None = None) -> None:
    await async_session.run_sync(lambda s: audit(s, actor, action, target, before, after))
