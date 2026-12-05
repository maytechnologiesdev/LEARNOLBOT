"""N4 (learning loop) and L4 (AI-assisted learning) tables."""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (Boolean, CheckConstraint, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, IdMixin, TimestampMixin, utcnow

_UUID = UUID(as_uuid=True)


def _user_fk():
    return mapped_column(_UUID, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)


class UserWord(Base, IdMixin, TimestampMixin):
    """One row per learner-word: created ONLY after Telegram confirms the word was sent (never twice as new)."""
    __tablename__ = "user_words"
    __table_args__ = (UniqueConstraint("user_id", "word_id", name="uq_user_words_pair"),
                      Index("ix_user_words_due", "user_id", "next_due_at"),
                      CheckConstraint("status IN ('learning','mastered')", name="status_valid"))
    user_id: Mapped[uuid.UUID] = _user_fk()
    word_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("words.id", ondelete="CASCADE"), nullable=False, index=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_review_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    successes: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    consecutive_successes: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    ease: Mapped[float] = mapped_column(Float, default=2.5, nullable=False)
    interval_days: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    retention_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="learning", server_default="learning", nullable=False)


class DeliveryLog(Base, IdMixin, TimestampMixin):
    """Idempotency record: (user, date, slot) is unique, so a retry can never double-send."""
    __tablename__ = "delivery_log"
    __table_args__ = (UniqueConstraint("user_id", "delivery_date", "slot", name="uq_delivery_log_slot"),
                      CheckConstraint("status IN ('pending','sent','failed','unreachable')", name="status_valid"))
    user_id: Mapped[uuid.UUID] = _user_fk()
    delivery_date: Mapped[date] = mapped_column(Date, nullable=False)
    slot: Mapped[str] = mapped_column(String(12), default="daily", server_default="daily", nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending", nullable=False)
    word_ids: Mapped[list] = mapped_column(JSONB, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str] = mapped_column(String(300), default="", server_default="", nullable=False)


class QuizQuestion(Base, IdMixin):
    """Questions are generated ahead of time and cached. `payload` holds prompt/options/answer/explanation."""
    __tablename__ = "quiz_questions"
    __table_args__ = (Index("ix_quiz_questions_word", "word_id", "qtype"),)
    word_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("words.id", ondelete="CASCADE"), nullable=False)
    qtype: Mapped[str] = mapped_column(String(30), nullable=False)
    level: Mapped[int] = mapped_column(Integer, nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    source: Mapped[str] = mapped_column(String(8), default="code", server_default="code", nullable=False)   # code | ai
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class QuizSession(Base, IdMixin):
    __tablename__ = "quiz_sessions"
    __table_args__ = (CheckConstraint("kind IN ('quiz','revision','tutoring')", name="kind_valid"),
                      CheckConstraint("status IN ('open','done')", name="status_valid"),
                      Index("ix_quiz_sessions_user_status", "user_id", "status"))
    user_id: Mapped[uuid.UUID] = _user_fk()
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(6), default="open", server_default="open", nullable=False)
    level: Mapped[int] = mapped_column(Integer, nullable=False)
    total: Mapped[int] = mapped_column(Integer, nullable=False)
    correct: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class QuizAttempt(Base, IdMixin):
    """Pre-created (unanswered) when a session starts; the answer is committed BEFORE the learner is told it was saved."""
    __tablename__ = "quiz_attempts"
    __table_args__ = (UniqueConstraint("session_id", "position", name="uq_quiz_attempts_position"),)
    session_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("quiz_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[uuid.UUID] = _user_fk()
    question_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("quiz_questions.id", ondelete="CASCADE"), nullable=False)
    word_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("words.id", ondelete="CASCADE"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    chosen_index: Mapped[int | None] = mapped_column(Integer)
    is_correct: Mapped[bool | None] = mapped_column(Boolean)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserAchievement(Base, IdMixin):
    __tablename__ = "user_achievements"
    __table_args__ = (UniqueConstraint("user_id", "code", name="uq_user_achievements_code"),)
    user_id: Mapped[uuid.UUID] = _user_fk()
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    earned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class UserProgress(Base, IdMixin, TimestampMixin):
    __tablename__ = "user_progress"
    user_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    streak: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    longest_streak: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    last_active_date: Mapped[date | None] = mapped_column(Date)
    last_reminder_date: Mapped[date | None] = mapped_column(Date)


# ---------------------------------------------------------------- L4
class WordExplanation(Base, IdMixin):
    """Generated once, reused for everyone (cache). band: 'deep' (levels 4-5) or 'tutor' (tutoring hint)."""
    __tablename__ = "word_explanations"
    __table_args__ = (UniqueConstraint("word_id", "band", name="uq_word_explanations_band"),)
    word_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("words.id", ondelete="CASCADE"), nullable=False, index=True)
    band: Mapped[str] = mapped_column(String(10), nullable=False)
    content: Mapped[dict] = mapped_column(JSONB, nullable=False)
    model_id: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class SentenceAttempt(Base, IdMixin):
    __tablename__ = "sentence_attempts"
    user_id: Mapped[uuid.UUID] = _user_fk()
    word_id: Mapped[uuid.UUID] = mapped_column(_UUID, ForeignKey("words.id", ondelete="CASCADE"), nullable=False, index=True)
    sentence: Mapped[str] = mapped_column(Text, nullable=False)
    scores: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
