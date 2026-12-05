"""Channel module, Phase 1 (Word of the Day and Idiom of the Day): cm_words, cm_idioms, cm_posts, cm_post_parts,
cm_preflight_results. New tables only, plain SQL like 0006 and 0007.

Revision ID: 0008
Revises: 0007
"""
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

_STATUS = "status IN ('draft','flagged','approved','scheduled','published','skipped')"
_LIVE = "status IN ('draft','flagged','approved','scheduled')"

UPGRADE_SQL = [
    f"""CREATE TABLE cm_words (
        id SERIAL NOT NULL,
        word VARCHAR(120) NOT NULL,
        norm_key VARCHAR(160) NOT NULL,
        spelling VARCHAR(200) DEFAULT '' NOT NULL,
        ipa VARCHAR(200) DEFAULT '' NOT NULL,
        part_of_speech VARCHAR(40) DEFAULT '' NOT NULL,
        definition TEXT DEFAULT '' NOT NULL,
        simple_definition TEXT DEFAULT '' NOT NULL,
        extra_meanings JSONB NOT NULL,
        usage_context TEXT DEFAULT '' NOT NULL,
        formal_informal_notes TEXT DEFAULT '' NOT NULL,
        common_mistakes JSONB NOT NULL,
        synonyms JSONB NOT NULL,
        antonyms JSONB NOT NULL,
        related_words JSONB NOT NULL,
        confusable_words JSONB NOT NULL,
        grammar_forms JSONB NOT NULL,
        examples JSONB NOT NULL,
        audio_file_id VARCHAR(400),
        quick_poll JSONB,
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
        CONSTRAINT pk_cm_words PRIMARY KEY (id),
        CONSTRAINT ck_cm_words_status_valid CHECK ({_STATUS})
    )""",
    "CREATE INDEX ix_cm_words_status ON cm_words (status)",
    "CREATE INDEX ix_cm_words_key ON cm_words (norm_key)",
    f"CREATE UNIQUE INDEX uq_cm_words_live_key ON cm_words (norm_key) WHERE {_LIVE}",
    f"""CREATE TABLE cm_idioms (
        id SERIAL NOT NULL,
        idiom VARCHAR(200) NOT NULL,
        norm_key VARCHAR(220) NOT NULL,
        meaning TEXT DEFAULT '' NOT NULL,
        simple_explanation TEXT DEFAULT '' NOT NULL,
        context TEXT DEFAULT '' NOT NULL,
        situations JSONB NOT NULL,
        register VARCHAR(20) DEFAULT '' NOT NULL,
        examples JSONB NOT NULL,
        common_mistakes JSONB NOT NULL,
        similar_idioms JSONB NOT NULL,
        when_not_to_use TEXT DEFAULT '' NOT NULL,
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
        CONSTRAINT pk_cm_idioms PRIMARY KEY (id),
        CONSTRAINT ck_cm_idioms_status_valid CHECK ({_STATUS})
    )""",
    "CREATE INDEX ix_cm_idioms_status ON cm_idioms (status)",
    "CREATE INDEX ix_cm_idioms_key ON cm_idioms (norm_key)",
    f"CREATE UNIQUE INDEX uq_cm_idioms_live_key ON cm_idioms (norm_key) WHERE {_LIVE}",
    """CREATE TABLE cm_posts (
        id SERIAL NOT NULL,
        chat_id BIGINT NOT NULL,
        content_type VARCHAR(8) NOT NULL,
        content_id INTEGER NOT NULL,
        post_date DATE NOT NULL,
        mode VARCHAR(8) DEFAULT 'auto' NOT NULL,
        status VARCHAR(10) DEFAULT 'running' NOT NULL,
        parts_total INTEGER NOT NULL,
        started_at TIMESTAMP WITH TIME ZONE NOT NULL,
        completed_at TIMESTAMP WITH TIME ZONE,
        requested_by VARCHAR(120) DEFAULT 'bot' NOT NULL,
        last_error TEXT DEFAULT '' NOT NULL,
        CONSTRAINT pk_cm_posts PRIMARY KEY (id),
        CONSTRAINT uq_cm_posts_one_per_day UNIQUE (chat_id, content_type, post_date),
        CONSTRAINT ck_cm_posts_content_type_valid CHECK (content_type IN ('word','idiom')),
        CONSTRAINT ck_cm_posts_status_valid CHECK (status IN ('running','completed','failed','stopped')),
        CONSTRAINT ck_cm_posts_mode_valid CHECK (mode IN ('auto','manual'))
    )""",
    "CREATE INDEX ix_cm_posts_started ON cm_posts (started_at)",
    """CREATE TABLE cm_post_parts (
        id SERIAL NOT NULL,
        post_id INTEGER NOT NULL,
        content_type VARCHAR(8) NOT NULL,
        content_id INTEGER NOT NULL,
        idempotency_key VARCHAR(160) NOT NULL,
        part_no INTEGER NOT NULL,
        piece_no INTEGER DEFAULT 1 NOT NULL,
        kind VARCHAR(8) DEFAULT 'text' NOT NULL,
        text TEXT DEFAULT '' NOT NULL,
        payload JSONB NOT NULL,
        delay_seconds INTEGER DEFAULT 0 NOT NULL,
        message_id BIGINT,
        status VARCHAR(12) DEFAULT 'pending' NOT NULL,
        claimed_at TIMESTAMP WITH TIME ZONE,
        sent_at TIMESTAMP WITH TIME ZONE,
        error TEXT DEFAULT '' NOT NULL,
        CONSTRAINT pk_cm_post_parts PRIMARY KEY (id),
        CONSTRAINT fk_cm_post_parts_post_id_cm_posts FOREIGN KEY (post_id) REFERENCES cm_posts (id) ON DELETE CASCADE,
        CONSTRAINT uq_cm_post_parts_piece UNIQUE (post_id, part_no, piece_no),
        CONSTRAINT uq_cm_post_parts_key UNIQUE (idempotency_key),
        CONSTRAINT ck_cm_post_parts_kind_valid CHECK (kind IN ('text','audio','poll')),
        CONSTRAINT ck_cm_post_parts_status_valid CHECK (status IN ('pending','sending','sent','unconfirmed','skipped','cancelled'))
    )""",
    "CREATE INDEX ix_cm_post_parts_content ON cm_post_parts (content_type, content_id)",
    """CREATE TABLE cm_preflight_results (
        chat_id BIGINT NOT NULL,
        activity VARCHAR(20) NOT NULL,
        for_date DATE NOT NULL,
        status VARCHAR(10) NOT NULL,
        checks JSONB NOT NULL,
        checked_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT pk_cm_preflight_results PRIMARY KEY (chat_id, activity, for_date)
    )""",
]

DOWNGRADE_SQL = [
    "DROP TABLE cm_preflight_results", "DROP TABLE cm_post_parts", "DROP TABLE cm_posts", "DROP TABLE cm_idioms", "DROP TABLE cm_words",
]


def upgrade() -> None:
    for stmt in UPGRADE_SQL:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE_SQL:
        op.execute(stmt)
