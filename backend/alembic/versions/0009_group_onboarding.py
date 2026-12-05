"""Channel module, Phase 2 (group onboarding): cm_group_settings. One new table, nothing existing changes.

Revision ID: 0009
Revises: 0008
"""
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

UPGRADE_SQL = [
    """CREATE TABLE cm_group_settings (
        chat_id BIGINT NOT NULL,
        active BOOLEAN DEFAULT true NOT NULL,
        welcome_enabled BOOLEAN DEFAULT true NOT NULL,
        welcome_text TEXT,
        restriction_enabled BOOLEAN DEFAULT true NOT NULL,
        ready BOOLEAN DEFAULT false NOT NULL,
        state VARCHAR(24) DEFAULT 'unknown' NOT NULL,
        bot_status VARCHAR(14) DEFAULT 'unknown' NOT NULL,
        missing JSONB NOT NULL,
        checked_at TIMESTAMP WITH TIME ZONE,
        request_key VARCHAR(200),
        added_by BIGINT,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_group_settings PRIMARY KEY (chat_id),
        CONSTRAINT fk_cm_group_settings_chat FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE
    )""",
]
DOWNGRADE_SQL = ["DROP TABLE IF EXISTS cm_group_settings"]


def upgrade() -> None:
    for stmt in UPGRADE_SQL:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE_SQL:
        op.execute(stmt)
