"""Channel and group management, Phase 2: one settings row per group.

The document's group_settings also lists schedule_overrides, mastery_threshold, assignment_table and timezone. Those are NOT
columns here: they already live in the Phase 0 layers (cm_settings rows for the chat, cm_chats.timezone), and a second copy
would drift. The Groups page shows them together. welcome_sent stays on cm_chats, where Phase 0 put it.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow


class CmGroupSettings(Base):
    __tablename__ = "cm_group_settings"
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)             # management on/off
    welcome_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    welcome_text: Mapped[str | None] = mapped_column(Text)                                                              # NULL = the default text
    restriction_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)  # classroom lock (Phase 4)
    ready: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)           # the gate: last preflight passed
    state: Mapped[str] = mapped_column(String(24), default="unknown", server_default="unknown", nullable=False)
    bot_status: Mapped[str] = mapped_column(String(14), default="unknown", server_default="unknown", nullable=False)
    missing: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    request_key: Mapped[str | None] = mapped_column(String(200))                                                       # the last problem the group was asked about
    added_by: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
