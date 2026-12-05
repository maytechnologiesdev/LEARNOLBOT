"""Channel module, Phase 9 (hardening and launch): cm_jobs.deferrals (jobs held back by the send pacer) and four new tables, cm_beats, cm_launch_items, cm_drill_runs and
cm_pilots. Nothing existing is renamed, widened or removed.

Revision ID: 0016
Revises: 0015
"""
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

UPGRADE_SQL = [
    "ALTER TABLE cm_jobs ADD COLUMN deferrals INTEGER DEFAULT 0 NOT NULL",
    """CREATE TABLE cm_beats (
        name VARCHAR(40) NOT NULL,
        at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_beats PRIMARY KEY (name)
    )""",
    """CREATE TABLE cm_launch_items (
        item_key VARCHAR(60) NOT NULL,
        status VARCHAR(8) DEFAULT 'open' NOT NULL,
        note TEXT DEFAULT '' NOT NULL,
        signed_by VARCHAR(120),
        signed_at TIMESTAMP WITH TIME ZONE,
        CONSTRAINT pk_cm_launch_items PRIMARY KEY (item_key),
        CONSTRAINT ck_cm_launch_items_status_valid CHECK (status IN ('open','signed'))
    )""",
    """CREATE TABLE cm_drill_runs (
        id SERIAL NOT NULL,
        drill VARCHAR(40) NOT NULL,
        result VARCHAR(8) NOT NULL,
        note TEXT DEFAULT '' NOT NULL,
        ran_by VARCHAR(120) NOT NULL,
        ran_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_drill_runs PRIMARY KEY (id),
        CONSTRAINT ck_cm_drill_runs_result_valid CHECK (result IN ('passed','failed'))
    )""",
    """CREATE TABLE cm_pilots (
        id SERIAL NOT NULL,
        started_at TIMESTAMP WITH TIME ZONE NOT NULL,
        ends_at TIMESTAMP WITH TIME ZONE NOT NULL,
        status VARCHAR(10) DEFAULT 'running' NOT NULL,
        started_by VARCHAR(120) NOT NULL,
        note TEXT DEFAULT '' NOT NULL,
        CONSTRAINT pk_cm_pilots PRIMARY KEY (id),
        CONSTRAINT ck_cm_pilots_status_valid CHECK (status IN ('running','finished','abandoned'))
    )""",
    "CREATE INDEX ix_cm_pilots_status ON cm_pilots (status)",
]
DOWNGRADE_SQL = [
    "DROP TABLE IF EXISTS cm_pilots",
    "DROP TABLE IF EXISTS cm_drill_runs",
    "DROP TABLE IF EXISTS cm_launch_items",
    "DROP TABLE IF EXISTS cm_beats",
    "ALTER TABLE cm_jobs DROP COLUMN IF EXISTS deferrals",
]


def upgrade() -> None:
    for stmt in UPGRADE_SQL:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE_SQL:
        op.execute(stmt)
