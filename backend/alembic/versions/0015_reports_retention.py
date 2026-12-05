"""Channel module, Phase 8 (reports, leaderboards, analytics, retention): seven new tables, cm_report_runs, cm_report_messages, cm_reports, cm_leaderboards,
cm_group_analytics, cm_retention_runs and cm_deletion_requests. Nothing existing is renamed, widened or removed.

Revision ID: 0015
Revises: 0014
"""
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

UPGRADE_SQL = [
    """CREATE TABLE cm_report_runs (
        id SERIAL NOT NULL,
        chat_id BIGINT NOT NULL,
        kind VARCHAR(5) NOT NULL,
        period_key VARCHAR(10) NOT NULL,
        period_start DATE NOT NULL,
        period_end DATE NOT NULL,
        due_at TIMESTAMP WITH TIME ZONE NOT NULL,
        status VARCHAR(10) DEFAULT 'planned' NOT NULL,
        revision INTEGER DEFAULT 0 NOT NULL,
        origin VARCHAR(8) DEFAULT 'auto' NOT NULL,
        participants INTEGER DEFAULT 0 NOT NULL,
        reports INTEGER DEFAULT 0 NOT NULL,
        flag_reason TEXT DEFAULT '' NOT NULL,
        built_at TIMESTAMP WITH TIME ZONE,
        posted_at TIMESTAMP WITH TIME ZONE,
        created_by VARCHAR(120) DEFAULT 'system' NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_report_runs PRIMARY KEY (id),
        CONSTRAINT uq_cm_report_runs_period UNIQUE (chat_id, kind, period_key),
        CONSTRAINT ck_cm_report_runs_kind_valid CHECK (kind IN ('week','month')),
        CONSTRAINT ck_cm_report_runs_status_valid CHECK (status IN ('planned','built','posted','late','failed','cancelled')),
        CONSTRAINT fk_cm_report_runs_chat_id_cm_chats FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE
    )""",
    "CREATE INDEX ix_cm_report_runs_chat_status ON cm_report_runs (chat_id, status)",
    """CREATE TABLE cm_report_messages (
        id SERIAL NOT NULL,
        run_id INTEGER NOT NULL,
        msg_key VARCHAR(120) NOT NULL,
        text TEXT DEFAULT '' NOT NULL,
        payload JSONB NOT NULL,
        status VARCHAR(12) DEFAULT 'pending' NOT NULL,
        message_id BIGINT,
        error TEXT DEFAULT '' NOT NULL,
        sent_at TIMESTAMP WITH TIME ZONE,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_report_messages PRIMARY KEY (id),
        CONSTRAINT uq_cm_report_messages_key UNIQUE (run_id, msg_key),
        CONSTRAINT ck_cm_report_messages_status_valid CHECK (status IN ('pending','sending','sent','unconfirmed')),
        CONSTRAINT fk_cm_report_messages_run_id_cm_report_runs FOREIGN KEY (run_id) REFERENCES cm_report_runs (id) ON DELETE CASCADE
    )""",
    "CREATE INDEX ix_cm_report_messages_run_id ON cm_report_messages (run_id)",
    """CREATE TABLE cm_reports (
        id SERIAL NOT NULL,
        learner_id BIGINT NOT NULL,
        chat_id BIGINT NOT NULL,
        period VARCHAR(5) NOT NULL,
        accuracy DOUBLE PRECISION,
        strengths JSONB NOT NULL,
        weaknesses JSONB NOT NULL,
        generated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        run_id INTEGER,
        period_key VARCHAR(10) NOT NULL,
        period_start DATE NOT NULL,
        period_end DATE NOT NULL,
        answered INTEGER DEFAULT 0 NOT NULL,
        correct INTEGER DEFAULT 0 NOT NULL,
        username_snapshot VARCHAR(64),
        record JSONB NOT NULL,
        status VARCHAR(12) DEFAULT '' NOT NULL,
        sent_at TIMESTAMP WITH TIME ZONE,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_reports PRIMARY KEY (id),
        CONSTRAINT uq_cm_reports_learner_period UNIQUE (chat_id, learner_id, period, period_key),
        CONSTRAINT ck_cm_reports_period_valid CHECK (period IN ('week','month')),
        CONSTRAINT ck_cm_reports_status_valid CHECK (status IN ('','sending','sent','unconfirmed','unreachable','skipped')),
        CONSTRAINT fk_cm_reports_chat_id_cm_chats FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE,
        CONSTRAINT fk_cm_reports_run_id_cm_report_runs FOREIGN KEY (run_id) REFERENCES cm_report_runs (id) ON DELETE SET NULL
    )""",
    "CREATE INDEX ix_cm_reports_learner ON cm_reports (learner_id)",
    "CREATE INDEX ix_cm_reports_run ON cm_reports (run_id)",
    """CREATE TABLE cm_leaderboards (
        chat_id BIGINT NOT NULL,
        period VARCHAR(5) NOT NULL,
        period_key VARCHAR(10) NOT NULL,
        learner_id BIGINT NOT NULL,
        score DOUBLE PRECISION NOT NULL,
        rank INTEGER NOT NULL,
        period_end DATE NOT NULL,
        answered INTEGER DEFAULT 0 NOT NULL,
        correct INTEGER DEFAULT 0 NOT NULL,
        accuracy DOUBLE PRECISION,
        username_snapshot VARCHAR(64),
        computed_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_leaderboards PRIMARY KEY (chat_id, period, period_key, learner_id),
        CONSTRAINT fk_cm_leaderboards_chat_id_cm_chats FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE cm_group_analytics (
        id SERIAL NOT NULL,
        chat_id BIGINT NOT NULL,
        period VARCHAR(5) NOT NULL,
        period_key VARCHAR(10) NOT NULL,
        period_start DATE NOT NULL,
        period_end DATE NOT NULL,
        data JSONB NOT NULL,
        generated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        source_purged_at TIMESTAMP WITH TIME ZONE,
        CONSTRAINT pk_cm_group_analytics PRIMARY KEY (id),
        CONSTRAINT uq_cm_group_analytics_period UNIQUE (chat_id, period, period_key),
        CONSTRAINT ck_cm_group_analytics_period_valid CHECK (period IN ('week','month')),
        CONSTRAINT fk_cm_group_analytics_chat_id_cm_chats FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE cm_retention_runs (
        id SERIAL NOT NULL,
        kind VARCHAR(10) NOT NULL,
        actor VARCHAR(120) DEFAULT 'bot' NOT NULL,
        status VARCHAR(8) DEFAULT 'running' NOT NULL,
        started_at TIMESTAMP WITH TIME ZONE NOT NULL,
        finished_at TIMESTAMP WITH TIME ZONE,
        detail JSONB NOT NULL,
        error TEXT DEFAULT '' NOT NULL,
        CONSTRAINT pk_cm_retention_runs PRIMARY KEY (id),
        CONSTRAINT ck_cm_retention_runs_status_valid CHECK (status IN ('running','done','failed'))
    )""",
    """CREATE TABLE cm_deletion_requests (
        id SERIAL NOT NULL,
        learner_id BIGINT NOT NULL,
        chat_id BIGINT,
        source VARCHAR(8) NOT NULL,
        requested_by VARCHAR(120) DEFAULT '' NOT NULL,
        status VARCHAR(8) DEFAULT 'pending' NOT NULL,
        requested_at TIMESTAMP WITH TIME ZONE NOT NULL,
        completed_at TIMESTAMP WITH TIME ZONE,
        counts JSONB NOT NULL,
        notice_status VARCHAR(12) DEFAULT '' NOT NULL,
        CONSTRAINT pk_cm_deletion_requests PRIMARY KEY (id),
        CONSTRAINT ck_cm_deletion_requests_status_valid CHECK (status IN ('pending','done','failed')),
        CONSTRAINT ck_cm_deletion_requests_source_valid CHECK (source IN ('learner','admin'))
    )""",
    "CREATE INDEX ix_cm_deletion_requests_learner ON cm_deletion_requests (learner_id, status)",
]
DOWNGRADE_SQL = [
    "DROP TABLE IF EXISTS cm_deletion_requests",
    "DROP TABLE IF EXISTS cm_retention_runs",
    "DROP TABLE IF EXISTS cm_group_analytics",
    "DROP TABLE IF EXISTS cm_leaderboards",
    "DROP TABLE IF EXISTS cm_reports",
    "DROP TABLE IF EXISTS cm_report_messages",
    "DROP TABLE IF EXISTS cm_report_runs",
]


def upgrade() -> None:
    for stmt in UPGRADE_SQL:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE_SQL:
        op.execute(stmt)
