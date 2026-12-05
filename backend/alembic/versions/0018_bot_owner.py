"""One bot: the owner is named by Telegram username in .env and bound by numeric ID on first contact (bot_owner, at most one row).

Revision ID: 0018
Revises: 0017
"""
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

UPGRADE_SQL = [
    """CREATE TABLE bot_owner (
        id SMALLINT NOT NULL,
        telegram_id BIGINT NOT NULL,
        username VARCHAR(64),
        bound_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        CONSTRAINT pk_bot_owner PRIMARY KEY (id),
        CONSTRAINT uq_bot_owner_telegram_id UNIQUE (telegram_id),
        CONSTRAINT ck_bot_owner_single_row CHECK (id = 1)
    )""",
]
DOWNGRADE_SQL = ["DROP TABLE IF EXISTS bot_owner"]


def upgrade() -> None:
    for stmt in UPGRADE_SQL:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE_SQL:
        op.execute(stmt)
