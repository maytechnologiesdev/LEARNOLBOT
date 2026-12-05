"""N6 minimal administration: announcements, notification_logs, incidents.last_alerted_at.

Plain SQL on purpose: the statements are literals that the test-suite parses and can run against any PostgreSQL
without importing Alembic or SQLAlchemy. Names follow the metadata naming convention (see app/database/base.py).

Revision ID: 0006
Revises: 0005
"""
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

UPGRADE_SQL = [
    """CREATE TABLE announcements (
        id UUID NOT NULL,
        created_by VARCHAR(120) NOT NULL,
        segment VARCHAR(20) NOT NULL,
        text TEXT NOT NULL,
        status VARCHAR(12) DEFAULT 'queued' NOT NULL,
        recipients_total INTEGER DEFAULT 0 NOT NULL,
        cursor_telegram_id BIGINT DEFAULT 0 NOT NULL,
        sent_count INTEGER DEFAULT 0 NOT NULL,
        unreachable_count INTEGER DEFAULT 0 NOT NULL,
        failed_count INTEGER DEFAULT 0 NOT NULL,
        started_at TIMESTAMP WITH TIME ZONE,
        finished_at TIMESTAMP WITH TIME ZONE,
        cancelled_by VARCHAR(120),
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_announcements PRIMARY KEY (id),
        CONSTRAINT ck_announcements_status_valid CHECK (status IN ('queued','sending','done','cancelled')),
        CONSTRAINT ck_announcements_recipients_non_negative CHECK (recipients_total >= 0)
    )""",
    "CREATE INDEX ix_announcements_status ON announcements (status)",
    """CREATE TABLE notification_logs (
        id UUID NOT NULL,
        announcement_id UUID NOT NULL,
        telegram_id BIGINT NOT NULL,
        status VARCHAR(12) DEFAULT 'pending' NOT NULL,
        error VARCHAR(200) DEFAULT '' NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        sent_at TIMESTAMP WITH TIME ZONE,
        CONSTRAINT pk_notification_logs PRIMARY KEY (id),
        CONSTRAINT fk_notification_logs_announcement_id_announcements FOREIGN KEY (announcement_id)
            REFERENCES announcements (id) ON DELETE CASCADE,
        CONSTRAINT uq_notification_logs_recipient UNIQUE (announcement_id, telegram_id),
        CONSTRAINT ck_notification_logs_status_valid CHECK (status IN ('pending','sent','unreachable','failed'))
    )""",
    "CREATE INDEX ix_notification_logs_announcement_id ON notification_logs (announcement_id)",
    "ALTER TABLE incidents ADD COLUMN last_alerted_at TIMESTAMP WITH TIME ZONE",
]

DOWNGRADE_SQL = [
    "ALTER TABLE incidents DROP COLUMN last_alerted_at",
    "DROP TABLE notification_logs",
    "DROP TABLE announcements",
]


def upgrade() -> None:
    for statement in UPGRADE_SQL:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE_SQL:
        op.execute(statement)
