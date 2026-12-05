"""N2 student bot core: learner status/reachability, profile, settings, level history.

Revision ID: 0002
Revises: 0001

Explicit operations only (never metadata.create_all). Constraint and index names follow the project
naming convention and are wrapped in op.f() so Alembic does not prefix them a second time.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    # ---- users: new columns (existing rows become active + reachable)
    op.add_column("users", sa.Column("username_snapshot", sa.String(length=64), nullable=True))
    op.add_column("users", sa.Column("status", sa.String(length=20), server_default="active", nullable=False))
    op.add_column("users", sa.Column("is_reachable", sa.Boolean(), server_default=sa.text("true"), nullable=False))
    op.add_column("users", sa.Column("unreachable_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(op.f("ck_users_status_valid"), "users", "status IN ('active','suspended')")

    # ---- user_profiles
    op.create_table(
        "user_profiles",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("user_id", _UUID, nullable=False),
        sa.Column("current_level", sa.Integer(), nullable=True),
        sa.Column("level_provisional", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("level_set_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_profiles")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_user_profiles_user_id_users"), ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", name=op.f("uq_user_profiles_user_id")),
    )

    # ---- user_settings
    op.create_table(
        "user_settings",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("user_id", _UUID, nullable=False),
        sa.Column("timezone", sa.String(length=64), server_default="Africa/Lagos", nullable=False),
        sa.Column("delivery_time", sa.Time(), server_default="08:00:00", nullable=False),
        sa.Column("daily_word_count", sa.Integer(), server_default="5", nullable=False),
        sa.Column("reminders_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_settings")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_user_settings_user_id_users"), ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", name=op.f("uq_user_settings_user_id")),
        sa.CheckConstraint("daily_word_count >= 1", name=op.f("ck_user_settings_daily_word_count_positive")),
    )

    # ---- level_history
    op.create_table(
        "level_history",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("user_id", _UUID, nullable=False),
        sa.Column("old_level", sa.Integer(), nullable=True),
        sa.Column("new_level", sa.Integer(), nullable=False),
        sa.Column("provisional", sa.Boolean(), nullable=False),
        sa.Column("source", sa.String(length=30), nullable=False),
        sa.Column("evidence", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_level_history")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_level_history_user_id_users"), ondelete="CASCADE"),
    )
    op.create_index(op.f("ix_level_history_user_id"), "level_history", ["user_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_level_history_user_id"), table_name="level_history")
    op.drop_table("level_history")
    op.drop_table("user_settings")
    op.drop_table("user_profiles")
    op.drop_constraint(op.f("ck_users_status_valid"), "users", type_="check")
    op.drop_column("users", "unreachable_at")
    op.drop_column("users", "is_reachable")
    op.drop_column("users", "status")
    op.drop_column("users", "username_snapshot")
