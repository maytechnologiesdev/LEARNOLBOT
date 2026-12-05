"""Admin notifications: the dashboard bell AND the Telegram outbox (one table, pushed by a sweep task)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database.models import AdminNotification


class AdminNotificationService:
    def __init__(self, session: Session):
        self.session = session

    def create(self, kind: str, title: str, body: str = "", ref_type: str | None = None, ref_id: str | None = None) -> AdminNotification:
        row = AdminNotification(kind=kind, title=title[:200], body=body, ref_type=ref_type, ref_id=ref_id)
        self.session.add(row)
        self.session.flush()
        return row

    def unread_count(self) -> int:
        return self.session.scalar(select(func.count()).select_from(AdminNotification).where(AdminNotification.read_at.is_(None))) or 0

    def recent(self, limit: int = 20) -> list[AdminNotification]:
        return list(self.session.scalars(select(AdminNotification).order_by(AdminNotification.created_at.desc()).limit(limit)))

    def mark_all_read(self) -> int:
        now = datetime.now(timezone.utc)
        rows = list(self.session.scalars(select(AdminNotification).where(AdminNotification.read_at.is_(None))))
        for r in rows:
            r.read_at = now
        return len(rows)

    def mark_read_for(self, ref_type: str, ref_id: str) -> None:
        """When the thing a notification is about has been handled, clear its bell entry."""
        now = datetime.now(timezone.utc)
        for r in self.session.scalars(select(AdminNotification).where(
                AdminNotification.ref_type == ref_type, AdminNotification.ref_id == ref_id, AdminNotification.read_at.is_(None))):
            r.read_at = now
