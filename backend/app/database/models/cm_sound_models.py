"""Channel module, Phase 6 tables: the Sound of the Day bank, the progress of a group lesson (where a cut-off lesson stopped) and the
group's lesson day. The channel posts reuse Phase 1's cm_posts / cm_post_parts (their content_type check now also allows 'sound').

'sounds' and 'sound_progress' of the build document are cm_sounds and cm_sound_progress. Nothing existing is renamed or removed.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow

_STATUS = "status IN ('draft','flagged','approved','scheduled','published','skipped')"


class CmSound(Base):
    __tablename__ = "cm_sounds"
    __table_args__ = (CheckConstraint(_STATUS, name="status_valid"),
                      CheckConstraint("kind IN ('vowel','consonant','')", name="kind_valid"),
                      Index("ix_cm_sounds_status", "status"), Index("ix_cm_sounds_key", "norm_key"),
                      Index("uq_cm_sounds_live_key", "norm_key", unique=True,
                            postgresql_where=text("status IN ('draft','flagged','approved','scheduled')")))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    norm_key: Mapped[str] = mapped_column(String(80), nullable=False)                 # the IPA without slashes: what repetition checks compare
    ipa: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    kind: Mapped[str] = mapped_column(String(10), default="", server_default="", nullable=False)       # vowel | consonant
    voicing: Mapped[str] = mapped_column(String(12), default="", server_default="", nullable=False)    # voiced | voiceless
    production: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    tongue: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    lips: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    teeth: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    airflow: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    example_words_by_position: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)      # {initial: [...], medial: [...], final: [...]}
    confusable_sounds: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    differences: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    common_errors: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    exercises: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)                      # [{concept, title, instructions, questions[]}]
    assessment_questions: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)           # [{concept, type, text, options, correct, explanation}]
    audio_file_ids: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)                 # {sound: id-or-url, <word>: id-or-url}
    status: Mapped[str] = mapped_column(String(10), default="draft", server_default="draft", nullable=False)
    flag_reason: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    scheduled_for: Mapped[date | None] = mapped_column(Date)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # ---- added beyond the document (same as words and idioms)
    validation: Mapped[dict | None] = mapped_column(JSONB)
    origin: Mapped[str] = mapped_column(String(12), default="manual", server_default="manual", nullable=False)
    model_id: Mapped[str | None] = mapped_column(String(80))
    created_by: Mapped[str] = mapped_column(String(120), default="", server_default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(120))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CmSoundProgress(Base):
    """sound_progress of the build document: one row for each group lesson that stopped before its plan was finished (the time limit, a
    cancel) or finished. `remaining` is what is left (the unfinished idea and everything after it), `completed_sections` and
    `stopped_at_section` say where it stopped, so a continuation never repeats a completed section."""
    __tablename__ = "cm_sound_progress"
    __table_args__ = (UniqueConstraint("session_id", name="uq_cm_sound_progress_session"),
                      CheckConstraint("status IN ('pending','continued','finished','dropped','cancelled')", name="status_valid"),
                      Index("ix_cm_sound_progress_chat_status", "chat_id", "status"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_sessions.id", ondelete="CASCADE"), nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), nullable=False)
    sound_id: Mapped[int | None] = mapped_column(Integer)
    completed_sections: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    stopped_at_section: Mapped[int | None] = mapped_column(Integer)                  # 1-based position in the plan; None when the lesson finished
    stopped_at_concept: Mapped[str] = mapped_column(String(80), default="", server_default="", nullable=False)
    remaining: Mapped[dict | None] = mapped_column(JSONB)                             # the plan still to teach, or None
    continuations: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)   # how many sessions have already carried this lesson
    status: Mapped[str] = mapped_column(String(10), default="pending", server_default="pending", nullable=False)
    continued_in_session_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmSoundDay(Base):
    """One row for each group and local day on which a sound lesson is queued (the Phase 4 cm_class_days of the sound lesson)."""
    __tablename__ = "cm_sound_days"
    __table_args__ = (UniqueConstraint("chat_id", "day", name="uq_cm_sound_days_day"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    sound_id: Mapped[int | None] = mapped_column(Integer)
    carry_progress_id: Mapped[int | None] = mapped_column(Integer)                    # the unfinished lesson finished first
    session_id: Mapped[int | None] = mapped_column(Integer)
    announced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str] = mapped_column(String(12), default="", server_default="", nullable=False)    # '' | done | unfinished | cancelled | missed | skipped
    note: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
