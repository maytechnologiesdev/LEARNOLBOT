"""N5 subscriptions, payments, activation codes, attempt limiting, admin notifications, web admin accounts.

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)
_JSONB = postgresql.JSONB(astext_type=sa.Text())
_NOW = sa.DateTime(timezone=True)
_OPEN = "status IN ('pending','verified','code_issued')"


def _ts():
    return [sa.Column("created_at", _NOW, nullable=False), sa.Column("updated_at", _NOW, nullable=False)]


def _pk(name):
    return sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{name}"))


def _fk(table, col, ref, ondelete="CASCADE"):
    return sa.ForeignKeyConstraint([col], [f"{ref}.id"], name=op.f(f"fk_{table}_{col}_{ref}"), ondelete=ondelete)


def upgrade() -> None:
    op.execute("CREATE SEQUENCE payment_reference_seq START 1")

    op.create_table(
        "subscription_plans",
        sa.Column("id", _UUID, nullable=False), sa.Column("code", sa.String(20), nullable=False), sa.Column("name", sa.String(60), nullable=False),
        sa.Column("price_kobo", sa.BigInteger(), nullable=False), sa.Column("duration_months", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False), *_ts(), _pk("subscription_plans"),
        sa.UniqueConstraint("code", name="uq_subscription_plans_code"),
        sa.CheckConstraint("price_kobo >= 0", name=op.f("ck_subscription_plans_price_non_negative")),
        sa.CheckConstraint("duration_months >= 0", name=op.f("ck_subscription_plans_duration_non_negative")))

    op.create_table(
        "plan_entitlements",
        sa.Column("id", _UUID, nullable=False), sa.Column("plan_id", _UUID, nullable=False), sa.Column("key", sa.String(60), nullable=False),
        sa.Column("value", _JSONB, nullable=False), _pk("plan_entitlements"), _fk("plan_entitlements", "plan_id", "subscription_plans"),
        sa.UniqueConstraint("plan_id", "key", name="uq_plan_entitlements_key"))

    op.create_table(
        "payment_requests",
        sa.Column("id", _UUID, nullable=False), sa.Column("reference", sa.String(20), nullable=False), sa.Column("user_id", _UUID, nullable=False),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False), sa.Column("username_snapshot", sa.String(64)),
        sa.Column("plan_id", _UUID, nullable=False), sa.Column("amount_kobo", sa.BigInteger(), nullable=False),
        sa.Column("months", sa.Integer(), nullable=False), sa.Column("status", sa.String(20), server_default="pending", nullable=False),
        sa.Column("cancelled_reason", sa.String(300)), *_ts(), _pk("payment_requests"),
        _fk("payment_requests", "user_id", "users"), _fk("payment_requests", "plan_id", "subscription_plans", "RESTRICT"),
        sa.UniqueConstraint("reference", name="uq_payment_requests_reference"),
        sa.CheckConstraint("status IN ('pending','verified','code_issued','activated','cancelled')", name=op.f("ck_payment_requests_status_valid")),
        sa.CheckConstraint("amount_kobo > 0", name=op.f("ck_payment_requests_amount_positive")))
    op.create_index(op.f("ix_payment_requests_user_id"), "payment_requests", ["user_id"])
    op.create_index(op.f("ix_payment_requests_telegram_id"), "payment_requests", ["telegram_id"])
    op.create_index(op.f("ix_payment_requests_status"), "payment_requests", ["status"])
    op.create_index("uq_payment_requests_one_open_per_user", "payment_requests", ["user_id"], unique=True, postgresql_where=sa.text(_OPEN))

    op.create_table(
        "payments",
        sa.Column("id", _UUID, nullable=False), sa.Column("request_id", _UUID, nullable=False), sa.Column("bank_reference", sa.String(64), nullable=False),
        sa.Column("amount_kobo", sa.BigInteger(), nullable=False), sa.Column("paid_on", sa.Date(), nullable=False),
        sa.Column("verified_by", sa.String(120), nullable=False), sa.Column("verified_at", _NOW, nullable=False), *_ts(), _pk("payments"),
        _fk("payments", "request_id", "payment_requests"),
        sa.UniqueConstraint("request_id", name="uq_payments_request_id"), sa.UniqueConstraint("bank_reference", name="uq_payments_bank_reference"),
        sa.CheckConstraint("amount_kobo > 0", name=op.f("ck_payments_amount_positive")))

    op.create_table(
        "activation_codes",
        sa.Column("id", _UUID, nullable=False), sa.Column("request_id", _UUID, nullable=False), sa.Column("user_id", _UUID, nullable=False),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False), sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(10), server_default="issued", nullable=False), sa.Column("issued_by", sa.String(120), nullable=False),
        sa.Column("issued_at", _NOW, nullable=False), sa.Column("expires_at", _NOW, nullable=False), sa.Column("used_at", _NOW),
        sa.Column("revoked_at", _NOW), sa.Column("revoked_reason", sa.String(300)), *_ts(), _pk("activation_codes"),
        _fk("activation_codes", "request_id", "payment_requests"), _fk("activation_codes", "user_id", "users"),
        sa.UniqueConstraint("code_hash", name="uq_activation_codes_code_hash"),
        sa.CheckConstraint("status IN ('issued','used','revoked')", name=op.f("ck_activation_codes_status_valid")))
    op.create_index(op.f("ix_activation_codes_request_id"), "activation_codes", ["request_id"])
    op.create_index("uq_activation_codes_one_issued_per_request", "activation_codes", ["request_id"], unique=True,
                    postgresql_where=sa.text("status = 'issued'"))

    op.create_table(
        "subscriptions",
        sa.Column("id", _UUID, nullable=False), sa.Column("user_id", _UUID, nullable=False), sa.Column("plan_id", _UUID, nullable=False),
        sa.Column("status", sa.String(10), server_default="active", nullable=False), sa.Column("starts_at", _NOW, nullable=False),
        sa.Column("expires_at", _NOW, nullable=False), sa.Column("anchor_day", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(20), nullable=False), *_ts(), _pk("subscriptions"),
        _fk("subscriptions", "user_id", "users"), _fk("subscriptions", "plan_id", "subscription_plans", "RESTRICT"),
        sa.CheckConstraint("status IN ('active','expired')", name=op.f("ck_subscriptions_status_valid")))
    op.create_index(op.f("ix_subscriptions_user_id"), "subscriptions", ["user_id"])
    op.create_index(op.f("ix_subscriptions_expires_at"), "subscriptions", ["expires_at"])
    op.create_index("uq_subscriptions_one_active_per_user", "subscriptions", ["user_id"], unique=True, postgresql_where=sa.text("status = 'active'"))

    op.create_table(
        "subscription_events",
        sa.Column("id", _UUID, nullable=False), sa.Column("subscription_id", _UUID), sa.Column("user_id", _UUID, nullable=False),
        sa.Column("event_type", sa.String(30), nullable=False), sa.Column("detail", _JSONB), sa.Column("actor", sa.String(120), nullable=False),
        sa.Column("dedupe_key", sa.String(120)), sa.Column("created_at", _NOW, nullable=False), _pk("subscription_events"),
        _fk("subscription_events", "subscription_id", "subscriptions", "SET NULL"), _fk("subscription_events", "user_id", "users"),
        sa.UniqueConstraint("dedupe_key", name="uq_subscription_events_dedupe_key"))
    op.create_index(op.f("ix_subscription_events_subscription_id"), "subscription_events", ["subscription_id"])
    op.create_index(op.f("ix_subscription_events_user_id"), "subscription_events", ["user_id"])

    op.create_table(
        "activation_attempts",
        sa.Column("id", _UUID, nullable=False), sa.Column("telegram_id", sa.BigInteger(), nullable=False), sa.Column("outcome", sa.String(10), nullable=False),
        sa.Column("attempted_at", _NOW, nullable=False), _pk("activation_attempts"),
        sa.CheckConstraint("outcome IN ('failed','success','blocked')", name=op.f("ck_activation_attempts_outcome_valid")))
    op.create_index("ix_activation_attempts_tg_time", "activation_attempts", ["telegram_id", "attempted_at"])

    op.create_table(
        "activation_lockouts",
        sa.Column("id", _UUID, nullable=False), sa.Column("telegram_id", sa.BigInteger(), nullable=False), sa.Column("username_snapshot", sa.String(64)),
        sa.Column("status", sa.String(10), server_default="open", nullable=False), sa.Column("failed_count", sa.Integer(), nullable=False),
        sa.Column("locked_at", _NOW, nullable=False), sa.Column("locked_until", _NOW, nullable=False), sa.Column("reset_by", sa.String(120)),
        sa.Column("reset_at", _NOW), sa.Column("note", sa.String(300)), _pk("activation_lockouts"),
        sa.CheckConstraint("status IN ('open','reset','expired')", name=op.f("ck_activation_lockouts_status_valid")))
    op.create_index(op.f("ix_activation_lockouts_telegram_id"), "activation_lockouts", ["telegram_id"])
    op.create_index("uq_activation_lockouts_one_open", "activation_lockouts", ["telegram_id"], unique=True, postgresql_where=sa.text("status = 'open'"))

    op.create_table(
        "admin_notifications",
        sa.Column("id", _UUID, nullable=False), sa.Column("kind", sa.String(30), nullable=False), sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False), sa.Column("ref_type", sa.String(30)), sa.Column("ref_id", sa.String(64)),
        sa.Column("created_at", _NOW, nullable=False), sa.Column("read_at", _NOW), sa.Column("telegram_sent_at", _NOW),
        sa.Column("telegram_attempts", sa.Integer(), server_default="0", nullable=False), _pk("admin_notifications"))
    op.create_index(op.f("ix_admin_notifications_created_at"), "admin_notifications", ["created_at"])

    op.create_table(
        "admin_web_accounts",
        sa.Column("id", _UUID, nullable=False), sa.Column("username", sa.String(60), nullable=False), sa.Column("password_hash", sa.String(300), nullable=False),
        sa.Column("role_name", sa.String(60), nullable=False), sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("failed_logins", sa.Integer(), server_default="0", nullable=False), sa.Column("locked_until", _NOW),
        sa.Column("session_version", sa.Integer(), server_default="1", nullable=False), sa.Column("last_login_at", _NOW), *_ts(),
        _pk("admin_web_accounts"), sa.UniqueConstraint("username", name="uq_admin_web_accounts_username"))

    # The spec says codes expire in 48 hours; N3 seeded 72. Only touch an untouched default.
    op.execute("""UPDATE system_settings SET value = '{"v": 48}'::jsonb
                  WHERE key = 'activation_code_expiry_hours' AND version = 1""")


def downgrade() -> None:
    for t in ("admin_web_accounts", "admin_notifications", "activation_lockouts", "activation_attempts", "subscription_events",
              "subscriptions", "activation_codes", "payments", "payment_requests", "plan_entitlements", "subscription_plans"):
        op.drop_table(t)
    op.execute("DROP SEQUENCE IF EXISTS payment_reference_seq")
