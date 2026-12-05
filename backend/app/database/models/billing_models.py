"""N5 tables: plans, payments, activation codes, subscriptions, attempt limiting, admin notifications, web admin accounts."""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, IdMixin, TimestampMixin, utcnow

_OPEN = "status IN ('pending','verified','code_issued')"


class SubscriptionPlan(Base, IdMixin, TimestampMixin):
    __tablename__ = "subscription_plans"
    __table_args__ = (CheckConstraint("price_kobo >= 0", name="price_non_negative"),
                      CheckConstraint("duration_months >= 0", name="duration_non_negative"))
    code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)          # 'free' | 'pro'
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    price_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)                   # admin-editable from the dashboard
    duration_months: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)


class PlanEntitlement(Base, IdMixin):
    __tablename__ = "plan_entitlements"
    __table_args__ = (UniqueConstraint("plan_id", "key", name="uq_plan_entitlements_key"),)
    plan_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("subscription_plans.id", ondelete="CASCADE"), nullable=False)
    key: Mapped[str] = mapped_column(String(60), nullable=False)
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)                           # {"v": ...}


class PaymentRequest(Base, IdMixin, TimestampMixin):
    __tablename__ = "payment_requests"
    __table_args__ = (
        CheckConstraint("status IN ('pending','verified','code_issued','activated','cancelled')", name="status_valid"),
        CheckConstraint("amount_kobo > 0", name="amount_positive"),
        Index("uq_payment_requests_one_open_per_user", "user_id", unique=True, postgresql_where=text(_OPEN)),
    )
    reference: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)       # ML-YYYY-NNNNNN
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    username_snapshot: Mapped[str | None] = mapped_column(String(64))
    plan_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("subscription_plans.id"), nullable=False)
    amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)                  # price SNAPSHOT at request time
    months: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending", nullable=False, index=True)
    cancelled_reason: Mapped[str | None] = mapped_column(String(300))


class Payment(Base, IdMixin, TimestampMixin):
    """A verified bank payment. Evidence is the bank reference, never a screenshot."""
    __tablename__ = "payments"
    __table_args__ = (UniqueConstraint("request_id", name="uq_payments_request_id"),
                      UniqueConstraint("bank_reference", name="uq_payments_bank_reference"),
                      CheckConstraint("amount_kobo > 0", name="amount_positive"))
    request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("payment_requests.id", ondelete="CASCADE"), nullable=False)
    bank_reference: Mapped[str] = mapped_column(String(64), nullable=False)               # normalised; one reference, one request
    amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    paid_on: Mapped[date] = mapped_column(Date, nullable=False)
    verified_by: Mapped[str] = mapped_column(String(120), nullable=False)
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ActivationCode(Base, IdMixin, TimestampMixin):
    __tablename__ = "activation_codes"
    __table_args__ = (
        CheckConstraint("status IN ('issued','used','revoked')", name="status_valid"),
        Index("uq_activation_codes_one_issued_per_request", "request_id", unique=True, postgresql_where=text("status = 'issued'")),
    )
    request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("payment_requests.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)                  # the code is bound to this learner
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)       # HMAC-SHA256 hex; no plaintext anywhere
    status: Mapped[str] = mapped_column(String(10), default="issued", server_default="issued", nullable=False)
    issued_by: Mapped[str] = mapped_column(String(120), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_reason: Mapped[str | None] = mapped_column(String(300))


class Subscription(Base, IdMixin, TimestampMixin):
    __tablename__ = "subscriptions"
    __table_args__ = (
        CheckConstraint("status IN ('active','expired')", name="status_valid"),
        Index("uq_subscriptions_one_active_per_user", "user_id", unique=True, postgresql_where=text("status = 'active'")),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    plan_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("subscription_plans.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="active", server_default="active", nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    anchor_day: Mapped[int] = mapped_column(Integer, nullable=False)                      # stops month-end drift when stacking
    source: Mapped[str] = mapped_column(String(20), nullable=False)                       # 'code' | 'manual'


class SubscriptionEvent(Base, IdMixin):
    """History is kept forever; expiry only ends the Pro entitlements."""
    __tablename__ = "subscription_events"
    subscription_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("subscriptions.id", ondelete="SET NULL"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(30), nullable=False)   # activated|extended|granted|expired|notice
    detail: Mapped[dict | None] = mapped_column(JSONB)
    actor: Mapped[str] = mapped_column(String(120), default="system", nullable=False)
    dedupe_key: Mapped[str | None] = mapped_column(String(120), unique=True)              # makes notices/expiry idempotent
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ActivationAttempt(Base, IdMixin):
    """Outcome only. The code the learner typed is never stored."""
    __tablename__ = "activation_attempts"
    __table_args__ = (Index("ix_activation_attempts_tg_time", "telegram_id", "attempted_at"),
                      CheckConstraint("outcome IN ('failed','success','blocked')", name="outcome_valid"))
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    outcome: Mapped[str] = mapped_column(String(10), nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ActivationLockout(Base, IdMixin):
    __tablename__ = "activation_lockouts"
    __table_args__ = (CheckConstraint("status IN ('open','reset','expired')", name="status_valid"),
                      Index("uq_activation_lockouts_one_open", "telegram_id", unique=True, postgresql_where=text("status = 'open'")))
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    username_snapshot: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(10), default="open", server_default="open", nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False)
    locked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    locked_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reset_by: Mapped[str | None] = mapped_column(String(120))
    reset_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(String(300))


class AdminNotification(Base, IdMixin):
    """Dashboard bell + Telegram outbox in one table. The sweep task pushes unsent rows to the Super Admin."""
    __tablename__ = "admin_notifications"
    kind: Mapped[str] = mapped_column(String(30), nullable=False)                          # payment_request | code_limit
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", nullable=False)
    ref_type: Mapped[str | None] = mapped_column(String(30))
    ref_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telegram_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telegram_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)


class AdminWebAccount(Base, IdMixin, TimestampMixin):
    __tablename__ = "admin_web_accounts"
    username: Mapped[str] = mapped_column(String(60), unique=True, nullable=False)        # stored upper-case
    password_hash: Mapped[str] = mapped_column(String(300), nullable=False)               # scrypt, salted
    role_name: Mapped[str] = mapped_column(String(60), default="super_admin", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    session_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)   # bump = sign out everywhere
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
