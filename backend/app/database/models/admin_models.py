"""N6 tables: broadcast announcements and their per-recipient delivery log."""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, IdMixin, TimestampMixin, utcnow


class Announcement(Base, IdMixin, TimestampMixin):
    """One admin broadcast. `cursor_telegram_id` is the keyset position, so a batch can resume after a crash."""
    __tablename__ = "announcements"
    __table_args__ = (CheckConstraint("status IN ('queued','sending','done','cancelled')", name="status_valid"),
                      CheckConstraint("recipients_total >= 0", name="recipients_non_negative"),
                      Index("ix_announcements_status", "status"))
    created_by: Mapped[str] = mapped_column(String(120), nullable=False)
    segment: Mapped[str] = mapped_column(String(20), nullable=False)          # all | free | pro | level:N
    text: Mapped[str] = mapped_column(Text, nullable=False)                   # plain text exactly as the admin wrote it
    status: Mapped[str] = mapped_column(String(12), default="queued", server_default="queued", nullable=False)
    recipients_total: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)   # snapshot at creation
    cursor_telegram_id: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0", nullable=False)
    sent_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    unreachable_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by: Mapped[str | None] = mapped_column(String(120))


class NotificationLog(Base, IdMixin):
    """Who was sent what. (announcement, learner) is unique, so a retried batch can never message anyone twice."""
    __tablename__ = "notification_logs"
    __table_args__ = (UniqueConstraint("announcement_id", "telegram_id", name="uq_notification_logs_recipient"),
                      CheckConstraint("status IN ('pending','sent','unreachable','failed')", name="status_valid"))
    announcement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("announcements.id", ondelete="CASCADE"),
                                                       nullable=False, index=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending", nullable=False)
    error: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
