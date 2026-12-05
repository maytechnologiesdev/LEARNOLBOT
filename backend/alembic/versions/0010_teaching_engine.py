"""Channel module, Phase 3 (teaching and assessment engine): sessions, sections, questions, responses, concept and learner stats,
and the session message outbox. Seven new tables, nothing existing changes.

Revision ID: 0010
Revises: 0009
"""
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

UPGRADE_SQL = [
    """CREATE TABLE cm_sessions (
        id SERIAL NOT NULL,
        chat_id BIGINT NOT NULL,
        kind VARCHAR(8) NOT NULL,
        day DATE NOT NULL,
        status VARCHAR(12) DEFAULT 'scheduled' NOT NULL,
        title VARCHAR(120) NOT NULL,
        plan JSONB NOT NULL,
        cursor JSONB NOT NULL,
        current_section INTEGER,
        current_question INTEGER,
        step_no INTEGER DEFAULT 0 NOT NULL,
        resumes INTEGER DEFAULT 0 NOT NULL,
        settings JSONB NOT NULL,
        is_test BOOLEAN DEFAULT false NOT NULL,
        pause_reason TEXT DEFAULT '' NOT NULL,
        created_by VARCHAR(120) DEFAULT 'system' NOT NULL,
        carryover_from INTEGER,
        started_at TIMESTAMP WITH TIME ZONE,
        ended_at TIMESTAMP WITH TIME ZONE,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_sessions PRIMARY KEY (id),
        CONSTRAINT fk_cm_sessions_chat_id_cm_chats FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE,
        CONSTRAINT fk_cm_sessions_carryover_from_cm_sessions FOREIGN KEY (carryover_from) REFERENCES cm_sessions (id) ON DELETE SET NULL,
        CONSTRAINT ck_cm_sessions_kind_valid CHECK (kind IN ('class','sound','mock','exam')),
        CONSTRAINT ck_cm_sessions_status_valid CHECK (status IN ('scheduled','running','paused','unfinished','done','cancelled'))
    )""",
    "CREATE INDEX ix_cm_sessions_chat_status ON cm_sessions (chat_id, status)",
    """CREATE TABLE cm_session_sections (
        id SERIAL NOT NULL,
        session_id INTEGER NOT NULL,
        position INTEGER NOT NULL,
        title VARCHAR(100) NOT NULL,
        status VARCHAR(8) DEFAULT 'running' NOT NULL,
        mastery_rate DOUBLE PRECISION,
        loops_used INTEGER DEFAULT 0 NOT NULL,
        started_at TIMESTAMP WITH TIME ZONE,
        ended_at TIMESTAMP WITH TIME ZONE,
        CONSTRAINT pk_cm_session_sections PRIMARY KEY (id),
        CONSTRAINT fk_cm_session_sections_session_id_cm_sessions FOREIGN KEY (session_id) REFERENCES cm_sessions (id) ON DELETE CASCADE,
        CONSTRAINT uq_cm_session_sections_position UNIQUE (session_id, position),
        CONSTRAINT ck_cm_session_sections_status_valid CHECK (status IN ('pending','running','done'))
    )""",
    """CREATE TABLE cm_questions (
        id SERIAL NOT NULL,
        session_id INTEGER NOT NULL,
        section_id INTEGER NOT NULL,
        section_pos INTEGER NOT NULL,
        concept_pos INTEGER NOT NULL,
        attempt_no INTEGER DEFAULT 1 NOT NULL,
        concept VARCHAR(80) NOT NULL,
        type VARCHAR(24) NOT NULL,
        text TEXT NOT NULL,
        options JSONB NOT NULL,
        correct_answer TEXT NOT NULL,
        marking_rule VARCHAR(20) DEFAULT 'option_text' NOT NULL,
        explanation TEXT DEFAULT '' NOT NULL,
        telegram_poll_id VARCHAR(64),
        message_id BIGINT,
        status VARCHAR(8) DEFAULT 'new' NOT NULL,
        sent_at TIMESTAMP WITH TIME ZONE,
        closed_at TIMESTAMP WITH TIME ZONE,
        responders INTEGER DEFAULT 0 NOT NULL,
        correct_count INTEGER DEFAULT 0 NOT NULL,
        skipped_count INTEGER DEFAULT 0 NOT NULL,
        CONSTRAINT pk_cm_questions PRIMARY KEY (id),
        CONSTRAINT fk_cm_questions_session_id_cm_sessions FOREIGN KEY (session_id) REFERENCES cm_sessions (id) ON DELETE CASCADE,
        CONSTRAINT fk_cm_questions_section_id_cm_session_sections FOREIGN KEY (section_id) REFERENCES cm_session_sections (id) ON DELETE CASCADE,
        CONSTRAINT uq_cm_questions_attempt UNIQUE (session_id, section_pos, concept_pos, attempt_no),
        CONSTRAINT ck_cm_questions_status_valid CHECK (status IN ('new','open','closed','void'))
    )""",
    "CREATE UNIQUE INDEX uq_cm_questions_poll ON cm_questions (telegram_poll_id) WHERE telegram_poll_id IS NOT NULL",
    """CREATE TABLE cm_responses (
        id SERIAL NOT NULL,
        question_id INTEGER NOT NULL,
        learner_id BIGINT NOT NULL,
        answer TEXT,
        correct_answer TEXT NOT NULL,
        is_correct BOOLEAN DEFAULT false NOT NULL,
        response_seconds DOUBLE PRECISION,
        attempt_no INTEGER DEFAULT 1 NOT NULL,
        skipped BOOLEAN DEFAULT false NOT NULL,
        answered_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_responses PRIMARY KEY (id),
        CONSTRAINT fk_cm_responses_question_id_cm_questions FOREIGN KEY (question_id) REFERENCES cm_questions (id) ON DELETE CASCADE,
        CONSTRAINT uq_cm_responses_once UNIQUE (question_id, learner_id)
    )""",
    "CREATE INDEX ix_cm_responses_learner ON cm_responses (learner_id)",
    """CREATE TABLE cm_concept_stats (
        chat_id BIGINT NOT NULL,
        concept VARCHAR(80) NOT NULL,
        label VARCHAR(80) NOT NULL,
        attempts INTEGER DEFAULT 0 NOT NULL,
        correct INTEGER DEFAULT 0 NOT NULL,
        last_seen TIMESTAMP WITH TIME ZONE,
        flagged BOOLEAN DEFAULT false NOT NULL,
        flag_reason TEXT DEFAULT '' NOT NULL,
        flagged_at TIMESTAMP WITH TIME ZONE,
        flagged_session_id INTEGER,
        CONSTRAINT pk_cm_concept_stats PRIMARY KEY (chat_id, concept),
        CONSTRAINT fk_cm_concept_stats_chat_id_cm_chats FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE cm_learner_stats (
        learner_id BIGINT NOT NULL,
        chat_id BIGINT NOT NULL,
        username_snapshot VARCHAR(64),
        answered INTEGER DEFAULT 0 NOT NULL,
        correct INTEGER DEFAULT 0 NOT NULL,
        accuracy DOUBLE PRECISION DEFAULT 0 NOT NULL,
        strengths JSONB NOT NULL,
        weaknesses JSONB NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_learner_stats PRIMARY KEY (learner_id, chat_id),
        CONSTRAINT fk_cm_learner_stats_chat_id_cm_chats FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE cm_session_messages (
        id SERIAL NOT NULL,
        session_id INTEGER NOT NULL,
        msg_key VARCHAR(200) NOT NULL,
        kind VARCHAR(6) NOT NULL,
        text TEXT DEFAULT '' NOT NULL,
        payload JSONB NOT NULL,
        status VARCHAR(12) DEFAULT 'pending' NOT NULL,
        message_id BIGINT,
        error TEXT DEFAULT '' NOT NULL,
        sent_at TIMESTAMP WITH TIME ZONE,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_session_messages PRIMARY KEY (id),
        CONSTRAINT fk_cm_session_messages_session_id_cm_sessions FOREIGN KEY (session_id) REFERENCES cm_sessions (id) ON DELETE CASCADE,
        CONSTRAINT uq_cm_session_messages_msg_key UNIQUE (msg_key),
        CONSTRAINT ck_cm_session_messages_kind_valid CHECK (kind IN ('text','poll')),
        CONSTRAINT ck_cm_session_messages_status_valid CHECK (status IN ('pending','sending','sent','unconfirmed'))
    )""",
    "CREATE INDEX ix_cm_session_messages_session_id ON cm_session_messages (session_id)",
]
DOWNGRADE_SQL = [f"DROP TABLE IF EXISTS {t}" for t in (
    "cm_session_messages", "cm_learner_stats", "cm_concept_stats", "cm_responses", "cm_questions", "cm_session_sections", "cm_sessions")]


def upgrade() -> None:
    for stmt in UPGRADE_SQL:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE_SQL:
        op.execute(stmt)
