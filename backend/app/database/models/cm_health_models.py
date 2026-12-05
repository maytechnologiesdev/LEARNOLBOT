"""Admin Audit & Health Centre: the last measurement the five-minute sweep took.

One row per name ('latest'). The sweep measures the webhook, Telegram's and the content provider's counters and the server's resources; those numbers exist only inside
the worker, so the sweep saves them here and the Health page (which runs in the web process) reads them. A snapshot older than 20 minutes is shown as stale, never as current.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow


class CmHealthSnapshot(Base):
    __tablename__ = "cm_health_snapshots"
    name: Mapped[str] = mapped_column(String(20), primary_key=True)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    data: Mapped[dict] = mapped_column(JSONB, nullable=False)
