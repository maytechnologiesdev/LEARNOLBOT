"""Channel and group management, Phase 3 tables: the teaching and assessment engine.

The document's `sessions`, `session_sections`, `questions`, `responses`, `concept_stats` and `learner_stats` are cm_sessions,
cm_session_sections, cm_questions, cm_responses, cm_concept_stats and cm_learner_stats (the learner bot already owns plain names).
cm_session_messages is new: one row per message a session sends, so no message is ever sent twice (same idea as Phase 1's
cm_post_parts). Two columns are renamed because their document names are SQL keywords: `date` is `day`, `order` is `position`.
Everything else is the document's column list, plus what the engine needs to resume at the exact question (plan, cursor, step_no).
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow


class CmSession(Base):
    __tablename__ = "cm_sessions"
    __table_args__ = (CheckConstraint("kind IN ('class','sound','mock','exam')", name="kind_valid"),
                      CheckConstraint("status IN ('scheduled','running','paused','unfinished','done','cancelled')", name="status_valid"),
                      Index("ix_cm_sessions_chat_status", "chat_id", "status"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)                                   # the document's `date`; the chat's local date
    status: Mapped[str] = mapped_column(String(12), default="scheduled", server_default="scheduled", nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    plan: Mapped[dict] = mapped_column(JSONB, nullable=False)                                 # sections, concepts, questions (session_rules.validate_plan)
    cursor: Mapped[dict] = mapped_column(JSONB, nullable=False)                               # where the session is: phase, section, concept, attempt, question
    current_section: Mapped[int | None] = mapped_column(Integer)                              # position (from 0) of the section being taught
    current_question: Mapped[int | None] = mapped_column(Integer)                             # cm_questions.id while a poll is open
    step_no: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)     # bumped each time the session waits; part of the job key
    resumes: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)     # resumes during this step; part of the job key
    settings: Mapped[dict] = mapped_column(JSONB, nullable=False)                             # threshold, fewest answers, loops, question seconds, time limit
    is_test: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    pause_reason: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    created_by: Mapped[str] = mapped_column(String(120), default="system", server_default="system", nullable=False)
    carryover_from: Mapped[int | None] = mapped_column(Integer, ForeignKey("cm_sessions.id", ondelete="SET NULL"))     # used by Phase 4
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmSessionSection(Base):
    __tablename__ = "cm_session_sections"
    __table_args__ = (UniqueConstraint("session_id", "position", name="uq_cm_session_sections_position"),
                      CheckConstraint("status IN ('pending','running','done')", name="status_valid"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_sessions.id", ondelete="CASCADE"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)                           # the document's `order`, counted from 0
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(8), default="running", server_default="running", nullable=False)
    mastery_rate: Mapped[float | None] = mapped_column(Float)                                # mean understanding rate of its concepts' last questions
    loops_used: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)   # re-teach loops used in the section
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CmQuestion(Base):
    __tablename__ = "cm_questions"
    __table_args__ = (UniqueConstraint("session_id", "section_pos", "concept_pos", "attempt_no", name="uq_cm_questions_attempt"),
                      CheckConstraint("status IN ('new','open','closed','void')", name="status_valid"),
                      Index("uq_cm_questions_poll", "telegram_poll_id", unique=True, postgresql_where=text("telegram_poll_id IS NOT NULL")))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_sessions.id", ondelete="CASCADE"), nullable=False)
    section_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_session_sections.id", ondelete="CASCADE"), nullable=False)
    section_pos: Mapped[int] = mapped_column(Integer, nullable=False)
    concept_pos: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)   # 1 = first ask; 2.. = after each re-teach loop
    concept: Mapped[str] = mapped_column(String(80), nullable=False)
    type: Mapped[str] = mapped_column(String(24), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    options: Mapped[list] = mapped_column(JSONB, nullable=False)                             # in the order Telegram showed them
    correct_answer: Mapped[str] = mapped_column(Text, nullable=False)
    marking_rule: Mapped[str] = mapped_column(String(20), default="option_text", server_default="option_text", nullable=False)
    explanation: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    telegram_poll_id: Mapped[str | None] = mapped_column(String(64))
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(8), default="new", server_default="new", nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    responders: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    correct_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    skipped_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)


class CmResponse(Base):
    __tablename__ = "cm_responses"
    __table_args__ = (UniqueConstraint("question_id", "learner_id", name="uq_cm_responses_once"),
                      Index("ix_cm_responses_learner", "learner_id"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    question_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_questions.id", ondelete="CASCADE"), nullable=False)
    learner_id: Mapped[int] = mapped_column(BigInteger, nullable=False)                      # the numeric Telegram ID, as everywhere in this system
    answer: Mapped[str | None] = mapped_column(Text)                                         # the option chosen; NULL when skipped
    correct_answer: Mapped[str] = mapped_column(Text, nullable=False)
    is_correct: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    response_seconds: Mapped[float | None] = mapped_column(Float)                            # time the update reached us minus the time the question was sent
    attempt_no: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    skipped: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    answered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmConceptStat(Base):
    __tablename__ = "cm_concept_stats"
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    concept: Mapped[str] = mapped_column(String(80), primary_key=True)                       # session_rules.norm_concept(label)
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)     # answers given
    correct: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    last_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    flagged: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)   # for later revision
    flag_reason: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    flagged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    flagged_session_id: Mapped[int | None] = mapped_column(Integer)


class CmLearnerStat(Base):
    __tablename__ = "cm_learner_stats"
    learner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    username_snapshot: Mapped[str | None] = mapped_column(String(64))                       # a changeable snapshot, for the admin's eyes only
    answered: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    correct: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    accuracy: Mapped[float] = mapped_column(Float, default=0, server_default="0", nullable=False)     # per cent
    strengths: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    weaknesses: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmSessionMessage(Base):
    __tablename__ = "cm_session_messages"
    __table_args__ = (CheckConstraint("kind IN ('text','poll','audio')", name="kind_valid"),
                      CheckConstraint("status IN ('pending','sending','sent','unconfirmed')", name="status_valid"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    msg_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)           # {session}:{step name}:{piece}: the idempotency key
    kind: Mapped[str] = mapped_column(String(6), nullable=False)
    text: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending", nullable=False)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    error: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
