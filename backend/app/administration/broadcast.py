"""BroadcastService (sync Session): audience selection, announcement lifecycle, per-recipient log.

The task in administration/tasks.py sends in small batches through the throttled student sender. Everything here is
database logic: it never talks to Telegram.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.administration.audit import audit
from app.administration.segments import Segment, announcement_html, parse_segment, validate_text  # noqa: F401
from app.core.errors import ValidationFailure
from app.core.settings_service import SettingsService
from app.database.models import Announcement, NotificationLog, Subscription, User, UserProfile
from app.subscriptions import rules


def _now() -> datetime:
    return datetime.now(timezone.utc)


def recipient_filter(segment: Segment, now: datetime | None = None):
    """WHERE clauses for who may receive a broadcast: active (not suspended), reachable learners in the audience."""
    now = now or _now()
    clauses = [User.status == "active", User.is_reachable.is_(True)]
    active_pro = select(Subscription.user_id).where(Subscription.status == "active", Subscription.expires_at > now)
    if segment.kind == "pro":
        clauses.append(User.id.in_(active_pro))
    elif segment.kind == "free":
        clauses.append(User.id.not_in(active_pro))
    elif segment.kind == "level":
        clauses.append(User.id.in_(select(UserProfile.user_id).where(UserProfile.current_level == segment.level)))
    return clauses


class BroadcastService:
    def __init__(self, session: Session):
        self.session = session
        self.settings = SettingsService(session)

    # ---- audience
    def count_recipients(self, segment: Segment) -> int:
        return self.session.scalar(select(func.count()).select_from(User).where(*recipient_filter(segment))) or 0

    def next_batch(self, segment: Segment, after_telegram_id: int, limit: int) -> list[int]:
        """Keyset pagination on telegram_id: stable even while learners join, leave or get suspended mid-broadcast."""
        q = (select(User.telegram_id).where(*recipient_filter(segment), User.telegram_id > after_telegram_id)
             .order_by(User.telegram_id).limit(limit))
        return list(self.session.scalars(q))

    # ---- lifecycle
    def max_chars(self) -> int:
        return int(self.settings.get("broadcast_max_chars"))

    def create(self, actor: rules.Actor, segment_raw: str, text: str) -> Announcement:
        rules.require(actor, "notifications.send")
        segment = parse_segment(segment_raw)
        text = validate_text(text, self.max_chars())
        total = self.count_recipients(segment)
        if total == 0:
            raise ValidationFailure(f"There is nobody in {segment.label} to send to.")
        row = Announcement(created_by=actor.id, segment=segment.key, text=text, status="queued", recipients_total=total)
        self.session.add(row)
        self.session.flush()
        audit(self.session, actor.id, "broadcast.create", str(row.id), None,
              {"segment": segment.key, "recipients": total, "chars": len(text)})          # the text itself stays in the table
        return row

    def cancel(self, actor: rules.Actor, announcement_id: uuid.UUID) -> Announcement:
        rules.require(actor, "notifications.send")
        row = self.session.get(Announcement, announcement_id, with_for_update=True)
        if row is None:
            raise ValidationFailure("Announcement not found.")
        if row.status not in ("queued", "sending"):
            raise ValidationFailure("That broadcast has already finished or was cancelled.")
        row.status, row.cancelled_by, row.finished_at = "cancelled", actor.id, _now()
        audit(self.session, actor.id, "broadcast.cancel", str(row.id), {"status": "sending"}, {"status": "cancelled"})
        return row

    def recent(self, limit: int = 8) -> list[Announcement]:
        return list(self.session.scalars(select(Announcement).order_by(Announcement.created_at.desc()).limit(limit)))

    def get(self, announcement_id: uuid.UUID, lock: bool = False) -> Announcement | None:
        return self.session.get(Announcement, announcement_id, with_for_update=lock)

    # ---- per-recipient log (idempotent)
    def open_recipients(self, announcement: Announcement, telegram_ids: list[int]) -> list[int]:
        """Create 'pending' log rows (no-op for existing ones) and return the ids that STILL need a message.
        Anyone already sent / unreachable / failed is skipped, so a retried batch never messages a learner twice."""
        if not telegram_ids:
            return []
        self.session.execute(pg_insert(NotificationLog).values(
            [{"id": uuid.uuid4(), "announcement_id": announcement.id, "telegram_id": t, "status": "pending", "error": "",
              "created_at": _now()} for t in telegram_ids]).on_conflict_do_nothing(constraint="uq_notification_logs_recipient"))
        pending = set(self.session.scalars(select(NotificationLog.telegram_id).where(
            NotificationLog.announcement_id == announcement.id, NotificationLog.telegram_id.in_(telegram_ids),
            NotificationLog.status == "pending")))
        return [t for t in telegram_ids if t in pending]

    def mark(self, announcement_id: uuid.UUID, telegram_id: int, status: str, error: str = "") -> None:
        if status not in ("sent", "unreachable", "failed"):
            raise ValueError(status)
        self.session.execute(update(NotificationLog).where(
            NotificationLog.announcement_id == announcement_id, NotificationLog.telegram_id == telegram_id)
            .values(status=status, error=error[:200], sent_at=_now() if status == "sent" else None))

    def refresh_counts(self, announcement: Announcement) -> None:
        rows = dict(self.session.execute(select(NotificationLog.status, func.count()).where(
            NotificationLog.announcement_id == announcement.id).group_by(NotificationLog.status)).all())
        announcement.sent_count = int(rows.get("sent", 0))
        announcement.unreachable_count = int(rows.get("unreachable", 0))
        announcement.failed_count = int(rows.get("failed", 0))

    def stuck(self, older_than: datetime) -> list[Announcement]:
        return list(self.session.scalars(select(Announcement).where(
            Announcement.status.in_(("queued", "sending")), Announcement.updated_at < older_than)))
