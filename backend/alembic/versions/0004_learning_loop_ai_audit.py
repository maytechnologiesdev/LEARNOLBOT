"""N4 learning loop, L4 AI-assisted learning, and the error-audit columns on incident_events.

Revision ID: 0004
Revises: 0003
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)
_JSONB = postgresql.JSONB(astext_type=sa.Text())
_NOW = sa.DateTime(timezone=True)


def _ts():
    return [sa.Column("created_at", _NOW, nullable=False), sa.Column("updated_at", _NOW, nullable=False)]


def _pk(name):
    return sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{name}"))


def _fk(table, col, ref, ondelete="CASCADE"):
    return sa.ForeignKeyConstraint([col], [f"{ref}.id"], name=op.f(f"fk_{table}_{col}_{ref}"), ondelete=ondelete)


def upgrade() -> None:
    # ---- error audit: who, doing what, and the friendly message they saw
    op.add_column("incident_events", sa.Column("telegram_id", sa.BigInteger(), nullable=True))
    op.add_column("incident_events", sa.Column("activity", sa.String(200), server_default="", nullable=False))
    op.add_column("incident_events", sa.Column("update_kind", sa.String(30), server_default="", nullable=False))
    op.add_column("incident_events", sa.Column("user_message", sa.Text(), server_default="", nullable=False))
    op.create_index(op.f("ix_incident_events_telegram_id"), "incident_events", ["telegram_id"])
    op.create_index("ix_incident_events_time", "incident_events", ["occurred_at"])

    # ---- N4
    op.create_table(
        "user_words",
        sa.Column("id", _UUID, nullable=False), sa.Column("user_id", _UUID, nullable=False), sa.Column("word_id", _UUID, nullable=False),
        sa.Column("first_seen_at", _NOW, nullable=False), sa.Column("last_review_at", _NOW), sa.Column("next_due_at", _NOW),
        sa.Column("successes", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failures", sa.Integer(), server_default="0", nullable=False),
        sa.Column("consecutive_successes", sa.Integer(), server_default="0", nullable=False),
        sa.Column("ease", sa.Float(), nullable=False), sa.Column("interval_days", sa.Float(), nullable=False),
        sa.Column("retention_score", sa.Float(), nullable=False),
        sa.Column("status", sa.String(10), server_default="learning", nullable=False), *_ts(),
        _pk("user_words"), _fk("user_words", "user_id", "users"), _fk("user_words", "word_id", "words"),
        sa.UniqueConstraint("user_id", "word_id", name="uq_user_words_pair"),
        sa.CheckConstraint("status IN ('learning','mastered')", name=op.f("ck_user_words_status_valid")))
    op.create_index(op.f("ix_user_words_user_id"), "user_words", ["user_id"])
    op.create_index(op.f("ix_user_words_word_id"), "user_words", ["word_id"])
    op.create_index("ix_user_words_due", "user_words", ["user_id", "next_due_at"])

    op.create_table(
        "delivery_log",
        sa.Column("id", _UUID, nullable=False), sa.Column("user_id", _UUID, nullable=False),
        sa.Column("delivery_date", sa.Date(), nullable=False), sa.Column("slot", sa.String(12), server_default="daily", nullable=False),
        sa.Column("status", sa.String(12), server_default="pending", nullable=False), sa.Column("word_ids", _JSONB, nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False), sa.Column("sent_at", _NOW),
        sa.Column("error", sa.String(300), server_default="", nullable=False), *_ts(),
        _pk("delivery_log"), _fk("delivery_log", "user_id", "users"),
        sa.UniqueConstraint("user_id", "delivery_date", "slot", name="uq_delivery_log_slot"),
        sa.CheckConstraint("status IN ('pending','sent','failed','unreachable')", name=op.f("ck_delivery_log_status_valid")))
    op.create_index(op.f("ix_delivery_log_user_id"), "delivery_log", ["user_id"])

    op.create_table(
        "quiz_questions",
        sa.Column("id", _UUID, nullable=False), sa.Column("word_id", _UUID, nullable=False), sa.Column("qtype", sa.String(30), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False), sa.Column("payload", _JSONB, nullable=False),
        sa.Column("source", sa.String(8), server_default="code", nullable=False), sa.Column("created_at", _NOW, nullable=False),
        _pk("quiz_questions"), _fk("quiz_questions", "word_id", "words"))
    op.create_index("ix_quiz_questions_word", "quiz_questions", ["word_id", "qtype"])

    op.create_table(
        "quiz_sessions",
        sa.Column("id", _UUID, nullable=False), sa.Column("user_id", _UUID, nullable=False), sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("status", sa.String(6), server_default="open", nullable=False), sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False), sa.Column("correct", sa.Integer(), server_default="0", nullable=False),
        sa.Column("started_at", _NOW, nullable=False), sa.Column("finished_at", _NOW),
        _pk("quiz_sessions"), _fk("quiz_sessions", "user_id", "users"),
        sa.CheckConstraint("kind IN ('quiz','revision','tutoring')", name=op.f("ck_quiz_sessions_kind_valid")),
        sa.CheckConstraint("status IN ('open','done')", name=op.f("ck_quiz_sessions_status_valid")))
    op.create_index(op.f("ix_quiz_sessions_user_id"), "quiz_sessions", ["user_id"])
    op.create_index("ix_quiz_sessions_user_status", "quiz_sessions", ["user_id", "status"])

    op.create_table(
        "quiz_attempts",
        sa.Column("id", _UUID, nullable=False), sa.Column("session_id", _UUID, nullable=False), sa.Column("user_id", _UUID, nullable=False),
        sa.Column("question_id", _UUID, nullable=False), sa.Column("word_id", _UUID, nullable=False),
        sa.Column("position", sa.Integer(), nullable=False), sa.Column("chosen_index", sa.Integer()),
        sa.Column("is_correct", sa.Boolean()), sa.Column("answered_at", _NOW),
        _pk("quiz_attempts"), _fk("quiz_attempts", "session_id", "quiz_sessions"), _fk("quiz_attempts", "user_id", "users"),
        _fk("quiz_attempts", "question_id", "quiz_questions"), _fk("quiz_attempts", "word_id", "words"),
        sa.UniqueConstraint("session_id", "position", name="uq_quiz_attempts_position"))
    op.create_index(op.f("ix_quiz_attempts_session_id"), "quiz_attempts", ["session_id"])
    op.create_index(op.f("ix_quiz_attempts_user_id"), "quiz_attempts", ["user_id"])

    op.create_table(
        "user_achievements",
        sa.Column("id", _UUID, nullable=False), sa.Column("user_id", _UUID, nullable=False), sa.Column("code", sa.String(40), nullable=False),
        sa.Column("earned_at", _NOW, nullable=False), _pk("user_achievements"), _fk("user_achievements", "user_id", "users"),
        sa.UniqueConstraint("user_id", "code", name="uq_user_achievements_code"))
    op.create_index(op.f("ix_user_achievements_user_id"), "user_achievements", ["user_id"])

    op.create_table(
        "user_progress",
        sa.Column("id", _UUID, nullable=False), sa.Column("user_id", _UUID, nullable=False),
        sa.Column("streak", sa.Integer(), server_default="0", nullable=False), sa.Column("longest_streak", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_active_date", sa.Date()), sa.Column("last_reminder_date", sa.Date()), *_ts(),
        _pk("user_progress"), _fk("user_progress", "user_id", "users"), sa.UniqueConstraint("user_id", name="uq_user_progress_user_id"))

    # ---- L4
    op.create_table(
        "word_explanations",
        sa.Column("id", _UUID, nullable=False), sa.Column("word_id", _UUID, nullable=False), sa.Column("band", sa.String(10), nullable=False),
        sa.Column("content", _JSONB, nullable=False), sa.Column("model_id", sa.String(80), nullable=False), sa.Column("created_at", _NOW, nullable=False),
        _pk("word_explanations"), _fk("word_explanations", "word_id", "words"),
        sa.UniqueConstraint("word_id", "band", name="uq_word_explanations_band"))
    op.create_index(op.f("ix_word_explanations_word_id"), "word_explanations", ["word_id"])

    op.create_table(
        "sentence_attempts",
        sa.Column("id", _UUID, nullable=False), sa.Column("user_id", _UUID, nullable=False), sa.Column("word_id", _UUID, nullable=False),
        sa.Column("sentence", sa.Text(), nullable=False), sa.Column("scores", _JSONB, nullable=False), sa.Column("created_at", _NOW, nullable=False),
        _pk("sentence_attempts"), _fk("sentence_attempts", "user_id", "users"), _fk("sentence_attempts", "word_id", "words"))
    op.create_index(op.f("ix_sentence_attempts_user_id"), "sentence_attempts", ["user_id"])
    op.create_index(op.f("ix_sentence_attempts_word_id"), "sentence_attempts", ["word_id"])


def downgrade() -> None:
    for t in ("sentence_attempts", "word_explanations", "user_progress", "user_achievements", "quiz_attempts",
              "quiz_sessions", "quiz_questions", "delivery_log", "user_words"):
        op.drop_table(t)
    op.drop_index("ix_incident_events_time", table_name="incident_events")
    op.drop_index(op.f("ix_incident_events_telegram_id"), table_name="incident_events")
    for c in ("user_message", "update_kind", "activity", "telegram_id"):
        op.drop_column("incident_events", c)
