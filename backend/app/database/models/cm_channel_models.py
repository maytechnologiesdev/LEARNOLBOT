"""Channel module, Phase 1 tables: the Word and Idiom of the Day banks, the posts made from them and their parts.

Kept in its own file (and migration 0008) so the nine Phase 0 tables stay exactly as they were.
'words' and 'idioms' of the build document are cm_words and cm_idioms: the learner-bot already owns 'words'.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (BigInteger, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint,
                        text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow

_STATUS = "status IN ('draft','flagged','approved','scheduled','published','skipped')"


class CmWord(Base):
    __tablename__ = "cm_words"
    __table_args__ = (CheckConstraint(_STATUS, name="status_valid"),
                      Index("ix_cm_words_status", "status"), Index("ix_cm_words_key", "norm_key"),
                      Index("uq_cm_words_live_key", "norm_key", unique=True,
                            postgresql_where=text("status IN ('draft','flagged','approved','scheduled')")))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    word: Mapped[str] = mapped_column(String(120), nullable=False)
    norm_key: Mapped[str] = mapped_column(String(160), nullable=False)               # what repetition checks compare
    spelling: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    ipa: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    part_of_speech: Mapped[str] = mapped_column(String(40), default="", server_default="", nullable=False)
    definition: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    simple_definition: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    extra_meanings: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    usage_context: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    formal_informal_notes: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    common_mistakes: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    synonyms: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    antonyms: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    related_words: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    confusable_words: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    grammar_forms: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    examples: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    audio_file_id: Mapped[str | None] = mapped_column(String(400))                  # a Telegram file ID, or an https URL until the first send
    quick_poll: Mapped[dict | None] = mapped_column(JSONB)                           # added: part 6 of the post needs it
    status: Mapped[str] = mapped_column(String(10), default="draft", server_default="draft", nullable=False)
    flag_reason: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    scheduled_for: Mapped[date | None] = mapped_column(Date)                         # the local date it should go out
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # ---- added beyond the document
    validation: Mapped[dict | None] = mapped_column(JSONB)                           # last check: report, source, who approved and how
    origin: Mapped[str] = mapped_column(String(12), default="manual", server_default="manual", nullable=False)   # manual | generated
    model_id: Mapped[str | None] = mapped_column(String(80))
    created_by: Mapped[str] = mapped_column(String(120), default="", server_default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(120))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CmIdiom(Base):
    __tablename__ = "cm_idioms"
    __table_args__ = (CheckConstraint(_STATUS, name="status_valid"),
                      Index("ix_cm_idioms_status", "status"), Index("ix_cm_idioms_key", "norm_key"),
                      Index("uq_cm_idioms_live_key", "norm_key", unique=True,
                            postgresql_where=text("status IN ('draft','flagged','approved','scheduled')")))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idiom: Mapped[str] = mapped_column(String(200), nullable=False)
    norm_key: Mapped[str] = mapped_column(String(220), nullable=False)
    meaning: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    simple_explanation: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    context: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    situations: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    register: Mapped[str] = mapped_column(String(20), default="", server_default="", nullable=False)
    examples: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    common_mistakes: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    similar_idioms: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    when_not_to_use: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="draft", server_default="draft", nullable=False)
    flag_reason: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    scheduled_for: Mapped[date | None] = mapped_column(Date)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    validation: Mapped[dict | None] = mapped_column(JSONB)
    origin: Mapped[str] = mapped_column(String(12), default="manual", server_default="manual", nullable=False)
    model_id: Mapped[str | None] = mapped_column(String(80))
    created_by: Mapped[str] = mapped_column(String(120), default="", server_default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(120))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CmPost(Base):
    """One publication of a word or idiom in a chat on a local date. Added so a word can be posted again after the
    repetition period without its old parts getting in the way, and so history has a row to show."""
    __tablename__ = "cm_posts"
    __table_args__ = (CheckConstraint("content_type IN ('word','idiom','sound')", name="content_type_valid"),
                      CheckConstraint("status IN ('running','completed','failed','stopped')", name="status_valid"),
                      CheckConstraint("mode IN ('auto','manual')", name="mode_valid"),
                      UniqueConstraint("chat_id", "content_type", "post_date", name="uq_cm_posts_one_per_day"),
                      Index("ix_cm_posts_started", "started_at"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    content_type: Mapped[str] = mapped_column(String(8), nullable=False)
    content_id: Mapped[int] = mapped_column(Integer, nullable=False)
    post_date: Mapped[date] = mapped_column(Date, nullable=False)                    # the chat's local date
    mode: Mapped[str] = mapped_column(String(8), default="auto", server_default="auto", nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="running", server_default="running", nullable=False)
    parts_total: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requested_by: Mapped[str] = mapped_column(String(120), default="bot", server_default="bot", nullable=False)
    last_error: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)


class CmPostPart(Base):
    """post_parts of the build document. One row per Telegram message: part_no is the staged part, piece_no counts the
    extra messages of a part whose text was longer than Telegram allows."""
    __tablename__ = "cm_post_parts"
    __table_args__ = (CheckConstraint("kind IN ('text','audio','poll')", name="kind_valid"),
                      CheckConstraint("status IN ('pending','sending','sent','unconfirmed','skipped','cancelled')", name="status_valid"),
                      UniqueConstraint("post_id", "part_no", "piece_no", name="uq_cm_post_parts_piece"),
                      UniqueConstraint("idempotency_key", name="uq_cm_post_parts_key"),
                      Index("ix_cm_post_parts_content", "content_type", "content_id"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("cm_posts.id", ondelete="CASCADE"), nullable=False)
    content_type: Mapped[str] = mapped_column(String(8), nullable=False)
    content_id: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)        # {chat}:{date}:{kind}.p{part}.{piece}: tracks this one message
    part_no: Mapped[int] = mapped_column(Integer, nullable=False)
    piece_no: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    kind: Mapped[str] = mapped_column(String(8), default="text", server_default="text", nullable=False)
    text: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    delay_seconds: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending", nullable=False)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))     # when the bot began sending it
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)


class CmPreflightResult(Base):
    """The last preflight for an activity on a date. The Upcoming schedule view of the Health Centre reads these."""
    __tablename__ = "cm_preflight_results"
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    activity: Mapped[str] = mapped_column(String(20), primary_key=True)
    for_date: Mapped[date] = mapped_column(Date, primary_key=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False)                  # ready | at_risk | blocked
    checks: Mapped[list] = mapped_column(JSONB, nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
