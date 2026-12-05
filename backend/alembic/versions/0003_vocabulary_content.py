"""N3 vocabulary content: categories, words (level + length guard), senses, examples, terms, pronunciation,
generation jobs, reviews and status history.

Revision ID: 0003
Revises: 0002

Explicit operations only (never metadata.create_all). Names are wrapped in op.f() to match the naming convention.
The generation-jobs table is created BEFORE words because words.generation_job_id points at it.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)
_JSONB = postgresql.JSONB(astext_type=sa.Text())


def _ts():
    return [sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False)]


def _term_table(name: str) -> None:
    op.create_table(
        name,
        sa.Column("id", _UUID, nullable=False),
        sa.Column("word_id", _UUID, nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("term", sa.String(length=40), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{name}")),
        sa.ForeignKeyConstraint(["word_id"], ["words.id"], name=op.f(f"fk_{name}_word_id_words"), ondelete="CASCADE"),
    )
    op.create_index(op.f(f"ix_{name}_word_id"), name, ["word_id"])


def upgrade() -> None:
    op.create_table(
        "word_categories",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("slug", sa.String(length=60), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("parent_id", _UUID, nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        *_ts(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_word_categories")),
        sa.ForeignKeyConstraint(["parent_id"], ["word_categories.id"],
                                name=op.f("fk_word_categories_parent_id_word_categories"), ondelete="SET NULL"),
        sa.UniqueConstraint("slug", name=op.f("uq_word_categories_slug")),
    )

    op.create_table(
        "vocabulary_generation_jobs",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("requested_by", sa.String(length=120), nullable=False),
        sa.Column("count_requested", sa.Integer(), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("topic", sa.String(length=60), nullable=False),
        sa.Column("word_type", sa.String(length=20), nullable=True),
        sa.Column("extras", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=12), server_default="queued", nullable=False),
        sa.Column("model_id", sa.String(length=80), nullable=False, server_default=""),
        sa.Column("length_plan", _JSONB, nullable=False),
        sa.Column("batches_run", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("words_created", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("words_rejected", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("result_summary", _JSONB, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        *_ts(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vocabulary_generation_jobs")),
        sa.CheckConstraint("status IN ('queued','running','succeeded','partial','failed')",
                           name=op.f("ck_vocabulary_generation_jobs_status_valid")),
        sa.CheckConstraint("level BETWEEN 1 AND 5", name=op.f("ck_vocabulary_generation_jobs_level_valid")),
        sa.CheckConstraint("count_requested BETWEEN 1 AND 200", name=op.f("ck_vocabulary_generation_jobs_count_valid")),
    )
    op.create_index(op.f("ix_vgj_status_updated"), "vocabulary_generation_jobs", ["status", "updated_at"])

    op.create_table(
        "words",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("headword", sa.String(length=64), nullable=False),
        sa.Column("word_norm", sa.String(length=64), nullable=False),
        sa.Column("lemma_norm", sa.String(length=64), nullable=False),
        sa.Column("word_length", sa.Integer(), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("category_id", _UUID, nullable=True),
        sa.Column("part_of_speech", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="draft", nullable=False),
        sa.Column("source", sa.String(length=10), nullable=False),
        sa.Column("etymology", sa.Text(), nullable=False, server_default=""),
        sa.Column("common_mistakes", sa.Text(), nullable=False, server_default=""),
        sa.Column("usage_note", sa.Text(), nullable=False, server_default=""),
        sa.Column("difficulty_score", sa.Float(), nullable=True),
        sa.Column("frequency_zipf", sa.Float(), nullable=True),
        sa.Column("trust_score", sa.Float(), nullable=True),
        sa.Column("review_flags", _JSONB, nullable=True),
        sa.Column("generation_job_id", _UUID, nullable=True),
        sa.Column("created_by", sa.String(length=120), nullable=False, server_default="system"),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        *_ts(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_words")),
        sa.ForeignKeyConstraint(["category_id"], ["word_categories.id"], name=op.f("fk_words_category_id_word_categories"),
                                ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["generation_job_id"], ["vocabulary_generation_jobs.id"],
                                name=op.f("fk_words_generation_job_id_vocabulary_generation_jobs"), ondelete="SET NULL"),
        sa.CheckConstraint("level BETWEEN 1 AND 5", name=op.f("ck_words_level_valid")),
        sa.CheckConstraint("word_length BETWEEN 1 AND 31", name=op.f("ck_words_length_valid")),
        sa.CheckConstraint("status IN ('draft','pending_approval','approved','published','rejected','archived',"
                           "'generating','validating')", name=op.f("ck_words_status_valid")),
        sa.CheckConstraint("source IN ('manual','import','ai','seed')", name=op.f("ck_words_source_valid")),
    )
    op.create_index(op.f("uq_words_live_headword"), "words", ["word_norm"], unique=True,
                    postgresql_where=sa.text("status NOT IN ('rejected','archived')"))
    op.create_index(op.f("ix_words_pick"), "words", ["status", "level", "category_id"])
    op.create_index(op.f("ix_words_level_length"), "words", ["level", "word_length"])
    op.create_index(op.f("ix_words_lemma_norm"), "words", ["lemma_norm"])
    op.create_index(op.f("ix_words_generation_job_id"), "words", ["generation_job_id"])

    op.create_table(
        "word_senses",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("word_id", _UUID, nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("pos", sa.String(length=20), nullable=False),
        sa.Column("definition", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_word_senses")),
        sa.ForeignKeyConstraint(["word_id"], ["words.id"], name=op.f("fk_word_senses_word_id_words"), ondelete="CASCADE"),
        sa.UniqueConstraint("word_id", "position", name=op.f("uq_word_senses_position")),
    )
    op.create_index(op.f("ix_word_senses_word_id"), "word_senses", ["word_id"])

    op.create_table(
        "word_examples",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("sense_id", _UUID, nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("sentence", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_word_examples")),
        sa.ForeignKeyConstraint(["sense_id"], ["word_senses.id"], name=op.f("fk_word_examples_sense_id_word_senses"),
                                ondelete="CASCADE"),
    )
    op.create_index(op.f("ix_word_examples_sense_id"), "word_examples", ["sense_id"])

    for table in ("word_synonyms", "word_antonyms", "word_related"):
        _term_table(table)

    op.create_table(
        "word_pronunciations",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("word_id", _UUID, nullable=False),
        sa.Column("ipa", sa.String(length=80), nullable=False),
        sa.Column("syllables", sa.String(length=60), nullable=False, server_default=""),
        sa.Column("telegram_audio_file_id", sa.String(length=255), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_word_pronunciations")),
        sa.ForeignKeyConstraint(["word_id"], ["words.id"], name=op.f("fk_word_pronunciations_word_id_words"),
                                ondelete="CASCADE"),
        sa.UniqueConstraint("word_id", name=op.f("uq_word_pronunciations_word_id")),
    )

    op.create_table(
        "vocabulary_reviews",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("word_id", _UUID, nullable=False),
        sa.Column("reviewer", sa.String(length=120), nullable=False),
        sa.Column("action", sa.String(length=20), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vocabulary_reviews")),
        sa.ForeignKeyConstraint(["word_id"], ["words.id"], name=op.f("fk_vocabulary_reviews_word_id_words"),
                                ondelete="CASCADE"),
    )
    op.create_index(op.f("ix_vocabulary_reviews_word_id"), "vocabulary_reviews", ["word_id"])

    op.create_table(
        "word_status_history",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("word_id", _UUID, nullable=False),
        sa.Column("from_status", sa.String(length=20), nullable=True),
        sa.Column("to_status", sa.String(length=20), nullable=False),
        sa.Column("actor", sa.String(length=120), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_word_status_history")),
        sa.ForeignKeyConstraint(["word_id"], ["words.id"], name=op.f("fk_word_status_history_word_id_words"),
                                ondelete="CASCADE"),
    )
    op.create_index(op.f("ix_word_status_history_word_id"), "word_status_history", ["word_id"])


def downgrade() -> None:
    for table in ("word_status_history", "vocabulary_reviews", "word_pronunciations", "word_related", "word_antonyms",
                  "word_synonyms", "word_examples", "word_senses", "words", "vocabulary_generation_jobs",
                  "word_categories"):
        op.drop_table(table)
