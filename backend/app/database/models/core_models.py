"""N1 tables: users stub, admin identity/RBAC, audit, settings, incidents, logs, dead letters."""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, IdMixin, TimestampMixin, utcnow


class User(Base, IdMixin, TimestampMixin):
    """A learner, identified ONLY by numeric Telegram ID (the username is a changeable snapshot)."""
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("status IN ('active','suspended')", name="status_valid"),)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False, index=True)
    username_snapshot: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="active", server_default="active", nullable=False)
    is_reachable: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    unreachable_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ---- Admin identity / RBAC -------------------------------------------------
class AdminPermission(Base, IdMixin):
    __tablename__ = "admin_permissions"
    code: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)  # e.g. "payments.verify"
    description: Mapped[str] = mapped_column(String(300), default="", nullable=False)


class AdminRole(Base, IdMixin, TimestampMixin):
    __tablename__ = "admin_roles"
    name: Mapped[str] = mapped_column(String(60), unique=True, nullable=False)
    permissions: Mapped[list[AdminPermission]] = relationship(secondary="admin_role_permissions", lazy="selectin")


class AdminRolePermission(Base):
    __tablename__ = "admin_role_permissions"
    role_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("admin_roles.id", ondelete="CASCADE"), primary_key=True)
    permission_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("admin_permissions.id", ondelete="CASCADE"), primary_key=True)


class AdminUser(Base, IdMixin, TimestampMixin):
    __tablename__ = "admin_users"
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    role_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("admin_roles.id"), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    role: Mapped[AdminRole] = relationship(lazy="selectin")


# ---- Audit (append-only: enforced by DB trigger in the migration) -----------
class AdminAuditLog(Base, IdMixin):
    __tablename__ = "admin_audit_logs"
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(120), nullable=False)       # "admin:<telegram_id>" or "system"
    action: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    target: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    correlation_id: Mapped[str | None] = mapped_column(String(64))


# ---- Runtime settings ------------------------------------------------------
class SystemSetting(Base, TimestampMixin):
    __tablename__ = "system_settings"
    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)            # {"v": <value>}
    value_type: Mapped[str] = mapped_column(String(20), nullable=False)   # int|float|bool|str|json
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    description: Mapped[str] = mapped_column(String(300), default="", nullable=False)


class SettingHistory(Base, IdMixin):
    __tablename__ = "setting_history"
    key: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    old_value: Mapped[dict | None] = mapped_column(JSONB)
    new_value: Mapped[dict] = mapped_column(JSONB, nullable=False)
    changed_by: Mapped[str] = mapped_column(String(120), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


# ---- Incidents -------------------------------------------------------------
class Incident(Base, IdMixin, TimestampMixin):
    __tablename__ = "incidents"
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    service: Mapped[str] = mapped_column(String(60), default="unknown", nullable=False)
    category: Mapped[str] = mapped_column(String(60), default="error", nullable=False)
    severity: Mapped[str] = mapped_column(String(12), default="medium", nullable=False)   # low|medium|high|critical
    status: Mapped[str] = mapped_column(String(20), default="open", nullable=False)       # open|investigating|resolved
    occurrence_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))   # N6: de-duplicates Super Admin alerts
    events: Mapped[list["IncidentEvent"]] = relationship(back_populates="incident")


class IncidentEvent(Base, IdMixin):
    __tablename__ = "incident_events"
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(64), index=True)
    exception_type: Mapped[str] = mapped_column(String(200), nullable=False)
    message: Mapped[str] = mapped_column(Text, default="", nullable=False)      # redacted
    traceback: Mapped[str] = mapped_column(Text, default="", nullable=False)    # redacted
    context: Mapped[dict | None] = mapped_column(JSONB)                          # redacted
    # Error-audit fields (migration 0004): who, doing what, and what THEY saw.
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    activity: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    update_kind: Mapped[str] = mapped_column(String(30), default="", server_default="", nullable=False)
    user_message: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)   # friendly text shown
    incident: Mapped[Incident] = relationship(back_populates="events")


class IncidentAffectedUser(Base, IdMixin):
    __tablename__ = "incident_affected_users"
    __table_args__ = (UniqueConstraint("incident_id", "telegram_id", name="uq_incident_affected_user"),)
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    activity: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    first_affected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class SystemLog(Base, IdMixin):
    """Persisted high-signal log lines (WARNING+); everything else stays in stdout."""
    __tablename__ = "system_logs"
    __table_args__ = (Index("ix_system_logs_time", "logged_at"),)
    logged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    level: Mapped[str] = mapped_column(String(12), nullable=False)
    logger: Mapped[str] = mapped_column(String(120), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(64), index=True)


class DeadLetterJob(Base, IdMixin, TimestampMixin):
    __tablename__ = "dead_letter_jobs"
    task_name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)              # redacted
    idempotency_key: Mapped[str | None] = mapped_column(String(200), unique=True)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)       # redacted
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    replayed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
