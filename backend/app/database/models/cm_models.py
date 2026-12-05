"""Channel and group management, Phase 0 tables. Prefix cm_ keeps them apart from the learner-bot tables.

The audit_log of the build document is the existing admin_audit_logs table (append-only trigger, before/after);
channel-module actions are written there with an action name starting 'cm.'.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow


class CmChat(Base):
    __tablename__ = "cm_chats"
    __table_args__ = (CheckConstraint("type IN ('channel','group','supergroup')", name="type_valid"),
                      CheckConstraint("status IN ('active','inactive','removed','disconnected')", name="status_valid"))
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    type: Mapped[str] = mapped_column(String(12), nullable=False)
    username: Mapped[str | None] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(14), default="active", server_default="active", nullable=False)
    timezone: Mapped[str | None] = mapped_column(String(64))              # NULL = no schedule may run (open item)
    welcome_sent: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmSetting(Base):
    __tablename__ = "cm_settings"
    __table_args__ = (UniqueConstraint("scope", "key", "is_override", name="uq_cm_settings_layer"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(24), nullable=False)       # 'global' or the chat_id as text
    key: Mapped[str] = mapped_column(String(80), nullable=False)
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)           # {"v": <value>}
    is_override: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[str] = mapped_column(String(120), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmUpdateSeen(Base):
    __tablename__ = "cm_updates_seen"
    bot: Mapped[str] = mapped_column(String(12), primary_key=True)
    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CmJob(Base):
    __tablename__ = "cm_jobs"
    __table_args__ = (CheckConstraint("status IN ('pending','running','retry','done','dead','cancelled')", name="status_valid"),
                      Index("ix_cm_jobs_due", "status", "run_at"))
    job_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)   # chat:date:step
    kind: Mapped[str] = mapped_column(String(60), nullable=False)
    chat_id: Mapped[int | None] = mapped_column(BigInteger)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="pending", server_default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    last_error: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deferrals: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)   # Phase 9: times the send pacer held it back


class CmDeadJob(Base):
    __tablename__ = "cm_dead_jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("cm_jobs.job_id", ondelete="CASCADE"), nullable=False, index=True)
    failed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    rerun_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))   # set when an admin re-runs it


class CmAdmin(Base):
    __tablename__ = "cm_admins"
    __table_args__ = (CheckConstraint("role IN ('Owner','Editor','Moderator')", name="role_valid"),
                      CheckConstraint("telegram_id IS NOT NULL OR web_username IS NOT NULL", name="has_identity"))
    admin_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    role: Mapped[str] = mapped_column(String(10), nullable=False)
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    web_username: Mapped[str | None] = mapped_column(String(64), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)


class CmActivity(Base):
    __tablename__ = "cm_activity_log"
    __table_args__ = (Index("ix_cm_activity_chat_time", "chat_id", "at"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int | None] = mapped_column(BigInteger)
    event: Mapped[str] = mapped_column(String(80), nullable=False)
    detail: Mapped[dict | None] = mapped_column(JSONB)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmAlert(Base):
    __tablename__ = "cm_alerts"
    __table_args__ = (CheckConstraint("severity IN ('info','warning','critical')", name="severity_valid"),
                      CheckConstraint("status IN ('open','acknowledged','resolved')", name="status_valid"),
                      Index("ix_cm_alerts_group", "type", "chat_id", "status"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    severity: Mapped[str] = mapped_column(String(10), nullable=False)
    type: Mapped[str] = mapped_column(String(60), nullable=False)
    chat_id: Mapped[int | None] = mapped_column(BigInteger)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(14), default="open", server_default="open", nullable=False)
    occurrences: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_by: Mapped[str | None] = mapped_column(String(120))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CmPermissionBackup(Base):
    __tablename__ = "cm_permission_backups"
    __table_args__ = (Index("uq_cm_permission_backups_one_open", "chat_id", unique=True, postgresql_where=text("restored_at IS NULL")),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    session_id: Mapped[int | None] = mapped_column(Integer)
    original_permissions: Mapped[dict] = mapped_column(JSONB, nullable=False)
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    restored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
