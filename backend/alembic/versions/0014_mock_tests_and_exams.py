"""Channel module, Phase 7 (Saturday mock tests and three-weekly examinations): six new tables, cm_tests, cm_test_questions, cm_test_requests, cm_test_attempts,
cm_test_answers and cm_test_messages. Nothing existing is renamed, widened or removed.

Revision ID: 0014
Revises: 0013
"""
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

UPGRADE_SQL = [
    """CREATE TABLE cm_tests (
        id SERIAL NOT NULL,
        kind VARCHAR(4) NOT NULL,
        chat_id BIGINT NOT NULL,
        scheduled_for TIMESTAMP WITH TIME ZONE NOT NULL,
        duration_minutes INTEGER NOT NULL,
        pass_mark INTEGER NOT NULL,
        status VARCHAR(10) DEFAULT 'planned' NOT NULL,
        window_closes_at TIMESTAMP WITH TIME ZONE NOT NULL,
        local_date DATE NOT NULL,
        revision INTEGER DEFAULT 0 NOT NULL,
        question_count INTEGER DEFAULT 0 NOT NULL,
        origin VARCHAR(8) DEFAULT 'auto' NOT NULL,
        allow_retake BOOLEAN DEFAULT false NOT NULL,
        retake_learners JSONB NOT NULL,
        plan JSONB NOT NULL,
        results JSONB NOT NULL,
        weak_concepts JSONB NOT NULL,
        weak_used_for_day DATE,
        flag_reason TEXT DEFAULT '' NOT NULL,
        opened_at TIMESTAMP WITH TIME ZONE,
        closed_at TIMESTAMP WITH TIME ZONE,
        released_at TIMESTAMP WITH TIME ZONE,
        created_by VARCHAR(120) DEFAULT 'system' NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_tests PRIMARY KEY (id),
        CONSTRAINT ck_cm_tests_kind_valid CHECK (kind IN ('mock','exam')),
        CONSTRAINT ck_cm_tests_status_valid CHECK (status IN ('planned','draft','ready','open','closed','released','cancelled','missed')),
        CONSTRAINT fk_cm_tests_chat_id_cm_chats FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE
    )""",
    "CREATE INDEX ix_cm_tests_chat_status ON cm_tests (chat_id, status)",
    "CREATE UNIQUE INDEX uq_cm_tests_live_day ON cm_tests (chat_id, kind, local_date) WHERE status <> 'cancelled'",
    """CREATE TABLE cm_test_questions (
        id SERIAL NOT NULL,
        test_id INTEGER NOT NULL,
        section VARCHAR(80) NOT NULL,
        concept VARCHAR(80) NOT NULL,
        type VARCHAR(24) NOT NULL,
        text TEXT NOT NULL,
        options JSONB NOT NULL,
        correct_answer TEXT NOT NULL,
        marking_rule VARCHAR(12) NOT NULL,
        position INTEGER NOT NULL,
        accepted JSONB NOT NULL,
        explanation TEXT DEFAULT '' NOT NULL,
        wrong_notes JSONB NOT NULL,
        examples JSONB NOT NULL,
        source VARCHAR(10) DEFAULT 'practice' NOT NULL,
        week INTEGER,
        CONSTRAINT pk_cm_test_questions PRIMARY KEY (id),
        CONSTRAINT uq_cm_test_questions_position UNIQUE (test_id, position),
        CONSTRAINT fk_cm_test_questions_test_id_cm_tests FOREIGN KEY (test_id) REFERENCES cm_tests (id) ON DELETE CASCADE
    )""",
    """CREATE TABLE cm_test_requests (
        test_id INTEGER NOT NULL,
        learner_id BIGINT NOT NULL,
        username_snapshot VARCHAR(64),
        requested_at TIMESTAMP WITH TIME ZONE NOT NULL,
        delivered_at TIMESTAMP WITH TIME ZONE,
        attempts INTEGER DEFAULT 0 NOT NULL,
        last_error TEXT DEFAULT '' NOT NULL,
        CONSTRAINT pk_cm_test_requests PRIMARY KEY (test_id, learner_id),
        CONSTRAINT fk_cm_test_requests_test_id_cm_tests FOREIGN KEY (test_id) REFERENCES cm_tests (id) ON DELETE CASCADE
    )""",
    """CREATE TABLE cm_test_attempts (
        id SERIAL NOT NULL,
        test_id INTEGER NOT NULL,
        learner_id BIGINT NOT NULL,
        started_at TIMESTAMP WITH TIME ZONE NOT NULL,
        submitted_at TIMESTAMP WITH TIME ZONE,
        score DOUBLE PRECISION,
        section_scores JSONB NOT NULL,
        status VARCHAR(12) DEFAULT 'in_progress' NOT NULL,
        attempt_no INTEGER DEFAULT 1 NOT NULL,
        username_snapshot VARCHAR(64),
        deadline_at TIMESTAMP WITH TIME ZONE NOT NULL,
        cursor INTEGER DEFAULT 0 NOT NULL,
        answered_count INTEGER DEFAULT 0 NOT NULL,
        correct_count INTEGER DEFAULT 0 NOT NULL,
        skipped_count INTEGER DEFAULT 0 NOT NULL,
        concept_scores JSONB NOT NULL,
        passed BOOLEAN,
        seconds_taken INTEGER,
        notice_status VARCHAR(12) DEFAULT '' NOT NULL,
        result_status VARCHAR(12) DEFAULT '' NOT NULL,
        result_sent_at TIMESTAMP WITH TIME ZONE,
        stats_recorded_at TIMESTAMP WITH TIME ZONE,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_test_attempts PRIMARY KEY (id),
        CONSTRAINT uq_cm_test_attempts_learner UNIQUE (test_id, learner_id, attempt_no),
        CONSTRAINT ck_cm_test_attempts_status_valid CHECK (status IN ('in_progress','submitted','expired','stopped')),
        CONSTRAINT fk_cm_test_attempts_test_id_cm_tests FOREIGN KEY (test_id) REFERENCES cm_tests (id) ON DELETE CASCADE
    )""",
    "CREATE INDEX ix_cm_test_attempts_learner ON cm_test_attempts (learner_id, status)",
    "CREATE INDEX ix_cm_test_attempts_deadline ON cm_test_attempts (status, deadline_at)",
    """CREATE TABLE cm_test_answers (
        attempt_id INTEGER NOT NULL,
        question_id INTEGER NOT NULL,
        answer TEXT,
        is_correct BOOLEAN DEFAULT false NOT NULL,
        skipped BOOLEAN DEFAULT false NOT NULL,
        answered_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_test_answers PRIMARY KEY (attempt_id, question_id),
        CONSTRAINT fk_cm_test_answers_attempt_id_cm_test_attempts FOREIGN KEY (attempt_id) REFERENCES cm_test_attempts (id) ON DELETE CASCADE,
        CONSTRAINT fk_cm_test_answers_question_id_cm_test_questions FOREIGN KEY (question_id) REFERENCES cm_test_questions (id) ON DELETE CASCADE
    )""",
    """CREATE TABLE cm_test_messages (
        id SERIAL NOT NULL,
        test_id INTEGER NOT NULL,
        msg_key VARCHAR(120) NOT NULL,
        text TEXT DEFAULT '' NOT NULL,
        payload JSONB NOT NULL,
        status VARCHAR(12) DEFAULT 'pending' NOT NULL,
        message_id BIGINT,
        error TEXT DEFAULT '' NOT NULL,
        sent_at TIMESTAMP WITH TIME ZONE,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_test_messages PRIMARY KEY (id),
        CONSTRAINT uq_cm_test_messages_key UNIQUE (test_id, msg_key),
        CONSTRAINT ck_cm_test_messages_status_valid CHECK (status IN ('pending','sending','sent','unconfirmed')),
        CONSTRAINT fk_cm_test_messages_test_id_cm_tests FOREIGN KEY (test_id) REFERENCES cm_tests (id) ON DELETE CASCADE
    )""",
    "CREATE INDEX ix_cm_test_messages_test_id ON cm_test_messages (test_id)",
]
DOWNGRADE_SQL = [
    "DROP TABLE IF EXISTS cm_test_messages",
    "DROP TABLE IF EXISTS cm_test_answers",
    "DROP TABLE IF EXISTS cm_test_attempts",
    "DROP TABLE IF EXISTS cm_test_requests",
    "DROP TABLE IF EXISTS cm_test_questions",
    "DROP TABLE IF EXISTS cm_tests",
]


def upgrade() -> None:
    for stmt in UPGRADE_SQL:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE_SQL:
        op.execute(stmt)
