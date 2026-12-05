"""Channel and group management, Phase 0 (foundations): cm_* tables. New tables only, plain SQL like 0006.

Revision ID: 0007
Revises: 0006
"""
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

UPGRADE_SQL = [
    """CREATE TABLE cm_chats (
        chat_id BIGINT NOT NULL,
        type VARCHAR(12) NOT NULL,
        username VARCHAR(64),
        title VARCHAR(200) DEFAULT '' NOT NULL,
        status VARCHAR(14) DEFAULT 'active' NOT NULL,
        timezone VARCHAR(64),
        welcome_sent BOOLEAN DEFAULT false NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_chats PRIMARY KEY (chat_id),
        CONSTRAINT ck_cm_chats_type_valid CHECK (type IN ('channel','group','supergroup')),
        CONSTRAINT ck_cm_chats_status_valid CHECK (status IN ('active','inactive','removed','disconnected'))
    )""",
    """CREATE TABLE cm_settings (
        id SERIAL NOT NULL,
        scope VARCHAR(24) NOT NULL,
        key VARCHAR(80) NOT NULL,
        value JSONB NOT NULL,
        is_override BOOLEAN DEFAULT false NOT NULL,
        expires_at TIMESTAMP WITH TIME ZONE,
        updated_by VARCHAR(120) NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_settings PRIMARY KEY (id),
        CONSTRAINT uq_cm_settings_layer UNIQUE (scope, key, is_override)
    )""",
    """CREATE TABLE cm_updates_seen (
        bot VARCHAR(12) NOT NULL,
        update_id BIGINT NOT NULL,
        received_at TIMESTAMP WITH TIME ZONE NOT NULL,
        completed_at TIMESTAMP WITH TIME ZONE,
        CONSTRAINT pk_cm_updates_seen PRIMARY KEY (bot, update_id)
    )""",
    "CREATE INDEX ix_cm_updates_seen_received_at ON cm_updates_seen (received_at)",
    """CREATE TABLE cm_jobs (
        job_id SERIAL NOT NULL,
        idempotency_key VARCHAR(200) NOT NULL,
        kind VARCHAR(60) NOT NULL,
        chat_id BIGINT,
        payload JSONB NOT NULL,
        run_at TIMESTAMP WITH TIME ZONE NOT NULL,
        status VARCHAR(10) DEFAULT 'pending' NOT NULL,
        attempts INTEGER DEFAULT 0 NOT NULL,
        last_error TEXT DEFAULT '' NOT NULL,
        locked_at TIMESTAMP WITH TIME ZONE,
        CONSTRAINT pk_cm_jobs PRIMARY KEY (job_id),
        CONSTRAINT uq_cm_jobs_idempotency_key UNIQUE (idempotency_key),
        CONSTRAINT ck_cm_jobs_status_valid CHECK (status IN ('pending','running','retry','done','dead','cancelled'))
    )""",
    "CREATE INDEX ix_cm_jobs_due ON cm_jobs (status, run_at)",
    """CREATE TABLE cm_dead_jobs (
        id SERIAL NOT NULL,
        job_id INTEGER NOT NULL,
        failed_at TIMESTAMP WITH TIME ZONE NOT NULL,
        reason TEXT NOT NULL,
        rerun_at TIMESTAMP WITH TIME ZONE,
        CONSTRAINT pk_cm_dead_jobs PRIMARY KEY (id),
        CONSTRAINT fk_cm_dead_jobs_job_id_cm_jobs FOREIGN KEY (job_id) REFERENCES cm_jobs (job_id) ON DELETE CASCADE
    )""",
    "CREATE INDEX ix_cm_dead_jobs_job_id ON cm_dead_jobs (job_id)",
    """CREATE TABLE cm_admins (
        admin_id SERIAL NOT NULL,
        name VARCHAR(120) NOT NULL,
        role VARCHAR(10) NOT NULL,
        telegram_id BIGINT,
        web_username VARCHAR(64),
        is_active BOOLEAN DEFAULT true NOT NULL,
        CONSTRAINT pk_cm_admins PRIMARY KEY (admin_id),
        CONSTRAINT uq_cm_admins_telegram_id UNIQUE (telegram_id),
        CONSTRAINT uq_cm_admins_web_username UNIQUE (web_username),
        CONSTRAINT ck_cm_admins_role_valid CHECK (role IN ('Owner','Editor','Moderator')),
        CONSTRAINT ck_cm_admins_has_identity CHECK (telegram_id IS NOT NULL OR web_username IS NOT NULL)
    )""",
    """CREATE TABLE cm_activity_log (
        id SERIAL NOT NULL,
        chat_id BIGINT,
        event VARCHAR(80) NOT NULL,
        detail JSONB,
        at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_activity_log PRIMARY KEY (id)
    )""",
    "CREATE INDEX ix_cm_activity_chat_time ON cm_activity_log (chat_id, at)",
    """CREATE TABLE cm_alerts (
        id SERIAL NOT NULL,
        severity VARCHAR(10) NOT NULL,
        type VARCHAR(60) NOT NULL,
        chat_id BIGINT,
        message TEXT NOT NULL,
        status VARCHAR(14) DEFAULT 'open' NOT NULL,
        occurrences INTEGER DEFAULT 1 NOT NULL,
        notes TEXT DEFAULT '' NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        last_seen_at TIMESTAMP WITH TIME ZONE NOT NULL,
        last_notified_at TIMESTAMP WITH TIME ZONE,
        acknowledged_by VARCHAR(120),
        resolved_at TIMESTAMP WITH TIME ZONE,
        CONSTRAINT pk_cm_alerts PRIMARY KEY (id),
        CONSTRAINT ck_cm_alerts_severity_valid CHECK (severity IN ('info','warning','critical')),
        CONSTRAINT ck_cm_alerts_status_valid CHECK (status IN ('open','acknowledged','resolved'))
    )""",
    "CREATE INDEX ix_cm_alerts_group ON cm_alerts (type, chat_id, status)",
    """CREATE TABLE cm_permission_backups (
        id SERIAL NOT NULL,
        chat_id BIGINT NOT NULL,
        session_id INTEGER,
        original_permissions JSONB NOT NULL,
        saved_at TIMESTAMP WITH TIME ZONE NOT NULL,
        restored_at TIMESTAMP WITH TIME ZONE,
        CONSTRAINT pk_cm_permission_backups PRIMARY KEY (id)
    )""",
    "CREATE UNIQUE INDEX uq_cm_permission_backups_one_open ON cm_permission_backups (chat_id) WHERE restored_at IS NULL",
]

DOWNGRADE_SQL = [
    "DROP TABLE cm_permission_backups", "DROP TABLE cm_alerts", "DROP TABLE cm_activity_log", "DROP TABLE cm_admins",
    "DROP TABLE cm_dead_jobs", "DROP TABLE cm_jobs", "DROP TABLE cm_updates_seen", "DROP TABLE cm_settings", "DROP TABLE cm_chats",
]


def upgrade() -> None:
    for stmt in UPGRADE_SQL:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE_SQL:
        op.execute(stmt)
