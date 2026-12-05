"""N2 tables: learner profile, settings, level history."""
from __future__ import annotations

import uuid
from datetime import datetime, time

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String, Time, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, IdMixin, TimestampMixin, utcnow

DEFAULT_TIMEZONE = "Africa/Lagos"
DEFAULT_DELIVERY_TIME = time(8, 0)
DEFAULT_DAILY_WORDS = 5


class UserProfile(Base, IdMixin, TimestampMixin):
    __tablename__ = "user_profiles"
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    current_level: Mapped[int | None] = mapped_column(Integer)           # NULL until placement completes
    level_provisional: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    level_set_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserSettings(Base, IdMixin, TimestampMixin):
    __tablename__ = "user_settings"
    __table_args__ = (CheckConstraint("daily_word_count >= 1", name="daily_word_count_positive"),)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), default=DEFAULT_TIMEZONE, server_default=DEFAULT_TIMEZONE, nullable=False)
    delivery_time: Mapped[time] = mapped_column(Time, default=DEFAULT_DELIVERY_TIME, server_default="08:00:00", nullable=False)
    daily_word_count: Mapped[int] = mapped_column(Integer, default=DEFAULT_DAILY_WORDS,
                                                  server_default=str(DEFAULT_DAILY_WORDS), nullable=False)
    reminders_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)


class LevelHistory(Base, IdMixin):
    __tablename__ = "level_history"
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    old_level: Mapped[int | None] = mapped_column(Integer)
    new_level: Mapped[int] = mapped_column(Integer, nullable=False)
    provisional: Mapped[bool] = mapped_column(Boolean, nullable=False)
    source: Mapped[str] = mapped_column(String(30), nullable=False)      # "placement" now; "assessment" in N4
    evidence: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
