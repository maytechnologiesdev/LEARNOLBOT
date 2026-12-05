"""Channel module, Admin Audit & Health Centre: cm_health_snapshots (the sweep's last measurement, so the Health page can show the live indicators).
Nothing existing is renamed, widened or removed.

Revision ID: 0017
Revises: 0016
"""
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

UPGRADE_SQL = [
    """CREATE TABLE cm_health_snapshots (
        name VARCHAR(20) NOT NULL,
        taken_at TIMESTAMP WITH TIME ZONE NOT NULL,
        data JSONB NOT NULL,
        CONSTRAINT pk_cm_health_snapshots PRIMARY KEY (name)
    )""",
]
DOWNGRADE_SQL = [
    "DROP TABLE IF EXISTS cm_health_snapshots",
]


def upgrade() -> None:
    for stmt in UPGRADE_SQL:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE_SQL:
        op.execute(stmt)
