"""N3 tables: vocabulary bank, review workflow and generation jobs."""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, IdMixin, TimestampMixin, utcnow

_UUID = UUID(as_uuid=True)


class WordCategory(Base, IdMixin, TimestampMixin):
    """Topic taxonomy (used for diversity in N4)."""
    __tablename__ = "word_categories"
    slug: Mapped[str] = mapped_column(String(60), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(_UUID, ForeignKey("word_categories.id", ondelete="SET NULL"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)


class Word(Base, IdMixin, TimestampMixin):
    __tablename__ = "words"
    __table_args__ = (
        CheckConstraint("level BETWEEN 1 AND 5", name="level_valid"),
        CheckConstraint("word_length BETWEEN 1 AND 31", name="length_valid"),
        CheckConstraint("status IN ('draft','pending_approval','approved','published','rejected','archived',"
                        "'generating','validating')", name="status_valid"),
        CheckConstraint("source IN ('manual','import','ai','seed')", name="source_valid"),
        # One LIVE entry per headword; rejected/archived words release it.
        Index("uq_words_live_headword", "word_norm", unique=True,
              postgresql_where=text("status NOT IN ('rejected','archived')")),
        Index("ix_words_pick", "status", "level", "category_id"),
        Index("ix_words_level_length", "level", "word_length"),
    )
    headword: Mapped[str] = mapped_column(String(64), nullable=False)
    word_norm: Mapped[str] = mapped_column(String(64), nullable=False)
    lemma_norm: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    word_length: Mapped[int] = mapped_column(Integer, nullable=False)       # letters only, 1..31
    level: Mapped[int] = mapped_column(Integer, nullable=False)
    category_id: Mapped[uuid.UUID | None] = mapped_column(_UUID, ForeignKey("word_categories.id", ondelete="SET NULL"))
    part_of_speech: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="draft", server_default="draft", nullable=False)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    etymology: Mapped[str] = mapped_column(Text, default="", nullable=False)
    common_mistakes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    usage_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    difficulty_score: Mapped[float | None] = mapped_column(Float)
    frequency_zipf: Mapped[float | None] = mapped_column(Float)
    trust_score: Mapped[float | None] = mapped_column(Float)                # L2 hook; unused in v1
    review_flags: Mapped[list | None] = mapped_column(JSONB)                # automatic-check warnings for the reviewer
    generation_job_id: Mapped[uuid.UUID | None] = mapped_column(
        _UUID, ForeignKey("vocabulary_generation_jobs.id", ondelete="SET NULL"), index=True)
    created_by: Mapped[str] = mapped_column(String(120), default="system", nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    senses: Mapped[list["WordSense"]] = relationship(back_populates="word", cascade="all, delete-orphan",
                                                     order_by="WordSense.position", lazy="selectin")
    synonyms: Mapped[list["WordSynonym"]] = relationship(cascade="all, delete-orphan", order_by="WordSynonym.position",
                                                         lazy="selectin")
    antonyms: Mapped[list["WordAntonym"]] = relationship(cascade="all, delete-orphan", order_by="WordAntonym.position",
                                                         lazy="selectin")
    related: Mapped[list["WordRelated"]] = relationship(cascade="all, delete-orphan", order_by="WordRelated.position",
                                                        lazy="selectin")
    pronunciation: Mapped["WordPronunciation | None"] = relationship(cascade="all, delete-orphan", uselist=False,
                                                                     lazy="selectin")
    category: Mapped[WordCategory | None] = relationship(lazy="joined")


class WordSense(Base, IdMixin):
    __tablename__ = "word_senses"
    __table_args__ = (UniqueConstraint("word_id", "position", name="uq_word_senses_position"),)
    word_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("words.id", ondelete="CASCADE"), nullable=False, index=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    pos: Mapped[str] = mapped_column(String(20), nullable=False)
    definition: Mapped[str] = mapped_column(Text, nullable=False)
    word: Mapped[Word] = relationship(back_populates="senses")
    examples: Mapped[list["WordExample"]] = relationship(cascade="all, delete-orphan", order_by="WordExample.position",
                                                         lazy="selectin")


class WordExample(Base, IdMixin):
    __tablename__ = "word_examples"
    sense_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("word_senses.id", ondelete="CASCADE"), nullable=False, index=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    sentence: Mapped[str] = mapped_column(Text, nullable=False)


class _Term:
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    term: Mapped[str] = mapped_column(String(40), nullable=False)


class WordSynonym(Base, IdMixin, _Term):
    __tablename__ = "word_synonyms"
    word_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("words.id", ondelete="CASCADE"), nullable=False, index=True)


class WordAntonym(Base, IdMixin, _Term):
    __tablename__ = "word_antonyms"
    word_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("words.id", ondelete="CASCADE"), nullable=False, index=True)


class WordRelated(Base, IdMixin, _Term):
    __tablename__ = "word_related"
    word_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("words.id", ondelete="CASCADE"), nullable=False, index=True)


class WordPronunciation(Base, IdMixin):
    __tablename__ = "word_pronunciations"
    word_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("words.id", ondelete="CASCADE"), unique=True, nullable=False)
    ipa: Mapped[str] = mapped_column(String(80), nullable=False)
    syllables: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    telegram_audio_file_id: Mapped[str | None] = mapped_column(String(255))   # N4: audio sent once, then reused


class VocabularyGenerationJob(Base, IdMixin, TimestampMixin):
    __tablename__ = "vocabulary_generation_jobs"
    __table_args__ = (
        CheckConstraint("status IN ('queued','running','succeeded','partial','failed')", name="status_valid"),
        CheckConstraint("level BETWEEN 1 AND 5", name="level_valid"),
        CheckConstraint("count_requested BETWEEN 1 AND 200", name="count_valid"),
        Index("ix_vgj_status_updated", "status", "updated_at"),
    )
    requested_by: Mapped[str] = mapped_column(String(120), nullable=False)
    count_requested: Mapped[int] = mapped_column(Integer, nullable=False)
    level: Mapped[int] = mapped_column(Integer, nullable=False)
    topic: Mapped[str] = mapped_column(String(60), nullable=False)
    word_type: Mapped[str | None] = mapped_column(String(20))
    extras: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="queued", server_default="queued", nullable=False)
    model_id: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    length_plan: Mapped[list] = mapped_column(JSONB, nullable=False)        # [{lo,hi,needed,filled}] = per-bucket progress
    batches_run: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    words_created: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    words_rejected: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    result_summary: Mapped[dict | None] = mapped_column(JSONB)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class VocabularyReview(Base, IdMixin):
    __tablename__ = "vocabulary_reviews"
    word_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("words.id", ondelete="CASCADE"), nullable=False, index=True)
    reviewer: Mapped[str] = mapped_column(String(120), nullable=False)
    action: Mapped[str] = mapped_column(String(20), nullable=False)       # approve|reject|edit|archive|publish|unpublish
    reason: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class WordStatusHistory(Base, IdMixin):
    __tablename__ = "word_status_history"
    word_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("words.id", ondelete="CASCADE"), nullable=False, index=True)
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str] = mapped_column(String(20), nullable=False)
    actor: Mapped[str] = mapped_column(String(120), nullable=False)
    reason: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
