"""Channel module, Phase 4 (daily class programme and classroom control): lesson plans, class days, the anonymised mistake log, the lock
record and the private-feedback counter. Five new tables, nothing existing changes.

Revision ID: 0011
Revises: 0010
"""
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

UPGRADE_SQL = [
    """CREATE TABLE cm_lesson_plans (
        id SERIAL NOT NULL,
        chat_id BIGINT NOT NULL,
        day DATE,
        topic VARCHAR(120) NOT NULL,
        intro TEXT DEFAULT '' NOT NULL,
        objectives JSONB NOT NULL,
        understand JSONB NOT NULL,
        estimated_minutes INTEGER,
        sections JSONB NOT NULL,
        assessment JSONB NOT NULL,
        carryover_flag BOOLEAN DEFAULT false NOT NULL,
        status VARCHAR(10) DEFAULT 'draft' NOT NULL,
        flag_reason TEXT DEFAULT '' NOT NULL,
        priority BOOLEAN DEFAULT false NOT NULL,
        origin VARCHAR(10) DEFAULT 'manual' NOT NULL,
        model_id VARCHAR(80),
        validation JSONB NOT NULL,
        source_session_id INTEGER,
        used_session_id INTEGER,
        created_by VARCHAR(120) DEFAULT 'system' NOT NULL,
        approved_by VARCHAR(120),
        approved_at TIMESTAMP WITH TIME ZONE,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_lesson_plans PRIMARY KEY (id),
        CONSTRAINT fk_cm_lesson_plans_chat_id_cm_chats FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE,
        CONSTRAINT ck_cm_lesson_plans_status_valid CHECK (status IN ('draft','flagged','approved','scheduled','used','skipped'))
    )""",
    "CREATE INDEX ix_cm_lesson_plans_chat_status ON cm_lesson_plans (chat_id, status)",
    """CREATE TABLE cm_class_days (
        id SERIAL NOT NULL,
        chat_id BIGINT NOT NULL,
        day DATE NOT NULL,
        lesson_plan_id INTEGER,
        carry_plan_id INTEGER,
        session_id INTEGER,
        weak_concepts JSONB NOT NULL,
        review_done_at TIMESTAMP WITH TIME ZONE,
        topic_announced_at TIMESTAMP WITH TIME ZONE,
        reminder_sent_at TIMESTAMP WITH TIME ZONE,
        closed_at TIMESTAMP WITH TIME ZONE,
        outcome VARCHAR(12) DEFAULT '' NOT NULL,
        dropped JSONB NOT NULL,
        note TEXT DEFAULT '' NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_class_days PRIMARY KEY (id),
        CONSTRAINT fk_cm_class_days_chat_id_cm_chats FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE,
        CONSTRAINT uq_cm_class_days_day UNIQUE (chat_id, day)
    )""",
    """CREATE TABLE cm_mistake_log (
        id SERIAL NOT NULL,
        chat_id BIGINT NOT NULL,
        day DATE NOT NULL,
        category VARCHAR(24) NOT NULL,
        anonymised_example VARCHAR(200) NOT NULL,
        count INTEGER DEFAULT 1 NOT NULL,
        CONSTRAINT pk_cm_mistake_log PRIMARY KEY (id),
        CONSTRAINT fk_cm_mistake_log_chat_id_cm_chats FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE,
        CONSTRAINT uq_cm_mistake_log_example UNIQUE (chat_id, day, category, anonymised_example)
    )""",
    """CREATE TABLE cm_lock_state (
        id SERIAL NOT NULL,
        chat_id BIGINT NOT NULL,
        session_id INTEGER,
        backup_id INTEGER,
        status VARCHAR(10) DEFAULT 'locking' NOT NULL,
        original_permissions JSONB NOT NULL,
        locked_at TIMESTAMP WITH TIME ZONE,
        unlocked_at TIMESTAMP WITH TIME ZONE,
        unlock_reason TEXT DEFAULT '' NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_lock_state PRIMARY KEY (id),
        CONSTRAINT ck_cm_lock_state_status_valid CHECK (status IN ('locking','locked','unlocked'))
    )""",
    "CREATE UNIQUE INDEX uq_cm_lock_state_one_open ON cm_lock_state (chat_id) WHERE unlocked_at IS NULL",
    """CREATE TABLE cm_feedback_counts (
        chat_id BIGINT NOT NULL,
        learner_id BIGINT NOT NULL,
        day DATE NOT NULL,
        count INTEGER DEFAULT 0 NOT NULL,
        CONSTRAINT pk_cm_feedback_counts PRIMARY KEY (chat_id, learner_id, day)
    )""",
]
DOWNGRADE_SQL = [f"DROP TABLE IF EXISTS {t}" for t in ("cm_feedback_counts", "cm_lock_state", "cm_mistake_log", "cm_class_days", "cm_lesson_plans")]


def upgrade() -> None:
    for stmt in UPGRADE_SQL:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE_SQL:
        op.execute(stmt)
