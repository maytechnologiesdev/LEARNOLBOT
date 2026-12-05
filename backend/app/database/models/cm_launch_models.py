"""Channel and group management, Phase 9 tables: the outage heartbeat, the launch checklist, the drill record and the pilot week.

cm_beats: one row per watched loop (name, last time it ran). The test sweep reads it to see how long the server was down and gives open attempts that time back.
cm_launch_items: the sign-off of each launch-checklist item (who, when, a note). cm_drill_runs: a failure drill run on staging (what, result, who). cm_pilots: the pilot week.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow


class CmBeat(Base):
    __tablename__ = "cm_beats"
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CmLaunchItem(Base):
    __tablename__ = "cm_launch_items"
    __table_args__ = (CheckConstraint("status IN ('open','signed')", name="status_valid"),)
    item_key: Mapped[str] = mapped_column(String(60), primary_key=True)
    status: Mapped[str] = mapped_column(String(8), default="open", server_default="open", nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    signed_by: Mapped[str | None] = mapped_column(String(120))
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CmDrillRun(Base):
    __tablename__ = "cm_drill_runs"
    __table_args__ = (CheckConstraint("result IN ('passed','failed')", name="result_valid"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    drill: Mapped[str] = mapped_column(String(40), nullable=False)
    result: Mapped[str] = mapped_column(String(8), nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    ran_by: Mapped[str] = mapped_column(String(120), nullable=False)
    ran_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmPilot(Base):
    __tablename__ = "cm_pilots"
    __table_args__ = (CheckConstraint("status IN ('running','finished','abandoned')", name="status_valid"),
                      Index("ix_cm_pilots_status", "status"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="running", server_default="running", nullable=False)
    started_by: Mapped[str] = mapped_column(String(120), nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
