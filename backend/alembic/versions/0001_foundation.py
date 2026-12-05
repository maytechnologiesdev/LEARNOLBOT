"""N1 foundation: identity, RBAC, audit (append-only), settings, incidents, logs, dead letters.

Revision ID: 0001
Revises:
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.database.base import Base
import app.database.models  # noqa: F401

# FROZEN. Migration 0001 must keep producing exactly the N1 schema forever. It therefore creates only
# these tables from the models (they have not changed since N1). `users`, `incidents` and `incident_events`
# are created explicitly in their N1 shape, because those models have grown since:
#   users           -> columns added in 0002
#   incident_events -> telegram_id, activity, update_kind, user_message added in 0004
#   incidents       -> last_alerted_at added in 0006
# (Building them from the models here made 0004 and 0006 fail with "column already exists".)
# Every later migration uses explicit Alembic operations, never metadata.create_all.
_N1_MODEL_TABLES = (
    "admin_permissions", "admin_roles", "admin_role_permissions", "admin_users", "admin_audit_logs",
    "system_settings", "setting_history", "incident_affected_users",
    "system_logs", "dead_letter_jobs",
)


def _n1_tables():
    return [Base.metadata.tables[name] for name in _N1_MODEL_TABLES]

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

_AUDIT_GUARD = """
CREATE OR REPLACE FUNCTION admin_audit_logs_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'admin_audit_logs is append-only';
END;
$$ LANGUAGE plpgsql;
"""


def _create_incidents_n1() -> None:
    """`incidents` and `incident_events` exactly as they were in N1 (see the note at the top)."""
    uuid_t = postgresql.UUID(as_uuid=True)
    tz = sa.DateTime(timezone=True)
    op.create_table(
        "incidents",
        sa.Column("id", uuid_t, nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("service", sa.String(length=60), nullable=False),
        sa.Column("category", sa.String(length=60), nullable=False),
        sa.Column("severity", sa.String(length=12), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("occurrence_count", sa.Integer(), nullable=False),
        sa.Column("first_seen_at", tz, nullable=False),
        sa.Column("last_seen_at", tz, nullable=False),
        sa.Column("created_at", tz, nullable=False),
        sa.Column("updated_at", tz, nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_incidents")),
        sa.UniqueConstraint("fingerprint", name=op.f("uq_incidents_fingerprint")),
    )
    op.create_table(
        "incident_events",
        sa.Column("id", uuid_t, nullable=False),
        sa.Column("incident_id", uuid_t, nullable=False),
        sa.Column("occurred_at", tz, nullable=False),
        sa.Column("correlation_id", sa.String(length=64), nullable=True),
        sa.Column("exception_type", sa.String(length=200), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("traceback", sa.Text(), nullable=False),
        sa.Column("context", postgresql.JSONB(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_incident_events")),
        sa.ForeignKeyConstraint(["incident_id"], ["incidents.id"], name=op.f("fk_incident_events_incident_id_incidents"),
                                ondelete="CASCADE"),
    )
    op.create_index(op.f("ix_incident_events_incident_id"), "incident_events", ["incident_id"])
    op.create_index(op.f("ix_incident_events_correlation_id"), "incident_events", ["correlation_id"])


def upgrade() -> None:
    bind = op.get_bind()
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
    )
    op.create_index(op.f("ix_users_telegram_id"), "users", ["telegram_id"], unique=True)
    _create_incidents_n1()
    Base.metadata.create_all(bind, tables=_n1_tables())   # the other N1 tables, exactly as modelled
    op.execute(_AUDIT_GUARD)
    op.execute("CREATE TRIGGER admin_audit_logs_no_update_delete BEFORE UPDATE OR DELETE ON admin_audit_logs "
               "FOR EACH ROW EXECUTE FUNCTION admin_audit_logs_immutable();")
    op.execute("CREATE TRIGGER admin_audit_logs_no_truncate BEFORE TRUNCATE ON admin_audit_logs "
               "FOR EACH STATEMENT EXECUTE FUNCTION admin_audit_logs_immutable();")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS admin_audit_logs_no_truncate ON admin_audit_logs;")
    op.execute("DROP TRIGGER IF EXISTS admin_audit_logs_no_update_delete ON admin_audit_logs;")
    op.execute("DROP FUNCTION IF EXISTS admin_audit_logs_immutable();")
    Base.metadata.drop_all(op.get_bind(), tables=_n1_tables())
    op.drop_table("incident_events")
    op.drop_table("incidents")
    op.drop_index(op.f("ix_users_telegram_id"), table_name="users")
    op.drop_table("users")
