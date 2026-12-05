"""Channel module, Phase 6 (Sound of the Day): three new tables (cm_sounds, cm_sound_progress, cm_sound_days) and two widened check
constraints: a channel post may now be of kind 'sound', and a session message may now be 'audio' (the audio of a sound lesson).
Nothing existing is renamed or removed.

Revision ID: 0013
Revises: 0012
"""
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

UPGRADE_SQL = [
    "ALTER TABLE cm_posts DROP CONSTRAINT ck_cm_posts_content_type_valid",
    "ALTER TABLE cm_posts ADD CONSTRAINT ck_cm_posts_content_type_valid CHECK (content_type IN ('word','idiom','sound'))",
    "ALTER TABLE cm_session_messages DROP CONSTRAINT ck_cm_session_messages_kind_valid",
    "ALTER TABLE cm_session_messages ADD CONSTRAINT ck_cm_session_messages_kind_valid CHECK (kind IN ('text','poll','audio'))",
    """CREATE TABLE cm_sounds (
        id SERIAL NOT NULL,
        name VARCHAR(120) NOT NULL,
        norm_key VARCHAR(80) NOT NULL,
        ipa VARCHAR(200) DEFAULT '' NOT NULL,
        kind VARCHAR(10) DEFAULT '' NOT NULL,
        voicing VARCHAR(12) DEFAULT '' NOT NULL,
        production TEXT DEFAULT '' NOT NULL,
        tongue TEXT DEFAULT '' NOT NULL,
        lips TEXT DEFAULT '' NOT NULL,
        teeth TEXT DEFAULT '' NOT NULL,
        airflow TEXT DEFAULT '' NOT NULL,
        example_words_by_position JSONB NOT NULL,
        confusable_sounds JSONB NOT NULL,
        differences TEXT DEFAULT '' NOT NULL,
        common_errors JSONB NOT NULL,
        exercises JSONB NOT NULL,
        assessment_questions JSONB NOT NULL,
        audio_file_ids JSONB NOT NULL,
        status VARCHAR(10) DEFAULT 'draft' NOT NULL,
        flag_reason TEXT DEFAULT '' NOT NULL,
        scheduled_for DATE,
        published_at TIMESTAMP WITH TIME ZONE,
        validation JSONB,
        origin VARCHAR(12) DEFAULT 'manual' NOT NULL,
        model_id VARCHAR(80),
        created_by VARCHAR(120) DEFAULT '' NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        approved_by VARCHAR(120),
        approved_at TIMESTAMP WITH TIME ZONE,
        CONSTRAINT pk_cm_sounds PRIMARY KEY (id),
        CONSTRAINT ck_cm_sounds_status_valid CHECK (status IN ('draft','flagged','approved','scheduled','published','skipped')),
        CONSTRAINT ck_cm_sounds_kind_valid CHECK (kind IN ('vowel','consonant',''))
    )""",
    "CREATE INDEX ix_cm_sounds_status ON cm_sounds (status)",
    "CREATE INDEX ix_cm_sounds_key ON cm_sounds (norm_key)",
    "CREATE UNIQUE INDEX uq_cm_sounds_live_key ON cm_sounds (norm_key) WHERE status IN ('draft','flagged','approved','scheduled')",
    """CREATE TABLE cm_sound_progress (
        id SERIAL NOT NULL,
        session_id INTEGER NOT NULL,
        chat_id BIGINT NOT NULL,
        sound_id INTEGER,
        completed_sections INTEGER DEFAULT 0 NOT NULL,
        stopped_at_section INTEGER,
        stopped_at_concept VARCHAR(80) DEFAULT '' NOT NULL,
        remaining JSONB,
        continuations INTEGER DEFAULT 0 NOT NULL,
        status VARCHAR(10) DEFAULT 'pending' NOT NULL,
        continued_in_session_id INTEGER,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_sound_progress PRIMARY KEY (id),
        CONSTRAINT uq_cm_sound_progress_session UNIQUE (session_id),
        CONSTRAINT ck_cm_sound_progress_status_valid CHECK (status IN ('pending','continued','finished','dropped','cancelled')),
        CONSTRAINT fk_cm_sound_progress_session_id_cm_sessions FOREIGN KEY (session_id) REFERENCES cm_sessions (id) ON DELETE CASCADE,
        CONSTRAINT fk_cm_sound_progress_chat_id_cm_chats FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE
    )""",
    "CREATE INDEX ix_cm_sound_progress_chat_status ON cm_sound_progress (chat_id, status)",
    """CREATE TABLE cm_sound_days (
        id SERIAL NOT NULL,
        chat_id BIGINT NOT NULL,
        day DATE NOT NULL,
        sound_id INTEGER,
        carry_progress_id INTEGER,
        session_id INTEGER,
        announced_at TIMESTAMP WITH TIME ZONE,
        closed_at TIMESTAMP WITH TIME ZONE,
        outcome VARCHAR(12) DEFAULT '' NOT NULL,
        note TEXT DEFAULT '' NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_sound_days PRIMARY KEY (id),
        CONSTRAINT uq_cm_sound_days_day UNIQUE (chat_id, day),
        CONSTRAINT fk_cm_sound_days_chat_id_cm_chats FOREIGN KEY (chat_id) REFERENCES cm_chats (chat_id) ON DELETE CASCADE
    )""",
]
DOWNGRADE_SQL = [
    "DROP TABLE IF EXISTS cm_sound_days",
    "DROP TABLE IF EXISTS cm_sound_progress",
    "DROP TABLE IF EXISTS cm_sounds",
    "DELETE FROM cm_session_messages WHERE kind = 'audio'",
    "ALTER TABLE cm_session_messages DROP CONSTRAINT ck_cm_session_messages_kind_valid",
    "ALTER TABLE cm_session_messages ADD CONSTRAINT ck_cm_session_messages_kind_valid CHECK (kind IN ('text','poll'))",
    "DELETE FROM cm_posts WHERE content_type = 'sound'",
    "ALTER TABLE cm_posts DROP CONSTRAINT ck_cm_posts_content_type_valid",
    "ALTER TABLE cm_posts ADD CONSTRAINT ck_cm_posts_content_type_valid CHECK (content_type IN ('word','idiom'))",
]


def upgrade() -> None:
    for stmt in UPGRADE_SQL:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE_SQL:
        op.execute(stmt)
