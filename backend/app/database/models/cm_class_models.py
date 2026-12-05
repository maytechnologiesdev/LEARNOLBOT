"""Channel and group management, Phase 4 tables: the daily class programme and the classroom lock.

The document's `mistake_log`, `lesson_plans` and `lock_state` are cm_mistake_log, cm_lesson_plans and cm_lock_state. Two tables are new:
cm_class_days (one row per group per local day: which lesson, which session, what was announced, what was dropped) and
cm_feedback_counts (how many private corrections a learner has had today; counts only, never the words).
Renamed because the document's names are SQL keywords: `date` is `day`. The document's lesson_plans `sections` column holds the
lesson's sections; `carryover_flag` marks a plan that is the unfinished remainder of an earlier class.

Privacy by construction: cm_mistake_log has NO learner column. A mistake is stored as a category and an anonymised example and a
count, so nothing in the database can say who made it.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow


class CmLessonPlan(Base):
    __tablename__ = "cm_lesson_plans"
    __table_args__ = (CheckConstraint("status IN ('draft','flagged','approved','scheduled','used','skipped')", name="status_valid"),
                      Index("ix_cm_lesson_plans_chat_status", "chat_id", "status"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), nullable=False)
    day: Mapped[date | None] = mapped_column(Date)                                            # the document's `date`: the day an admin chose for it (NULL = the queue)
    topic: Mapped[str] = mapped_column(String(120), nullable=False)
    intro: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)   # the short introduction in the announcement
    objectives: Mapped[list] = mapped_column(JSONB, nullable=False)
    understand: Mapped[list] = mapped_column(JSONB, nullable=False)                          # what learners should understand by the end
    estimated_minutes: Mapped[int | None] = mapped_column(Integer)                           # NULL = worked out from the plan
    sections: Mapped[list] = mapped_column(JSONB, nullable=False)                            # session_rules sections: concepts, explanations, questions
    assessment: Mapped[list] = mapped_column(JSONB, nullable=False)                          # the final assessment's questions, each tied to a concept
    practice: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"), nullable=False)   # Phase 5: questions for the take-away assignment (written, or drafted and approved with the lesson)
    carryover_flag: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="draft", server_default="draft", nullable=False)
    flag_reason: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    priority: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)    # an admin's 'use this today' replacement
    origin: Mapped[str] = mapped_column(String(10), default="manual", server_default="manual", nullable=False)     # manual | generated | carryover
    model_id: Mapped[str | None] = mapped_column(String(80))
    validation: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)           # what the model was unsure about; who approved and against what
    source_session_id: Mapped[int | None] = mapped_column(Integer)                           # for a carry-over: the session it was left over from
    used_session_id: Mapped[int | None] = mapped_column(Integer)
    created_by: Mapped[str] = mapped_column(String(120), default="system", server_default="system", nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(120))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmClassDay(Base):
    __tablename__ = "cm_class_days"
    __table_args__ = (UniqueConstraint("chat_id", "day", name="uq_cm_class_days_day"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)                                   # the chat's local date
    lesson_plan_id: Mapped[int | None] = mapped_column(Integer)                              # today's lesson
    carry_plan_id: Mapped[int | None] = mapped_column(Integer)                               # the carried-over remainder finished first
    session_id: Mapped[int | None] = mapped_column(Integer)
    weak_concepts: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)         # from the morning review (Phase 5); they steer the topic
    review_done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    topic_announced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))              # the class was closed out (carry-over decided, plan marked)
    outcome: Mapped[str] = mapped_column(String(12), default="", server_default="", nullable=False)   # '' | done | unfinished | cancelled | missed | skipped
    dropped: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)               # carried sections unfinished again: summarised in the take-away, never carried twice
    note: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmMistakeLog(Base):
    __tablename__ = "cm_mistake_log"
    __table_args__ = (UniqueConstraint("chat_id", "day", "category", "anonymised_example", name="uq_cm_mistake_log_example"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    category: Mapped[str] = mapped_column(String(24), nullable=False)
    anonymised_example: Mapped[str] = mapped_column(String(200), nullable=False)
    count: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)


class CmLockState(Base):
    __tablename__ = "cm_lock_state"
    __table_args__ = (CheckConstraint("status IN ('locking','locked','unlocked')", name="status_valid"),
                      Index("uq_cm_lock_state_one_open", "chat_id", unique=True, postgresql_where=text("unlocked_at IS NULL")))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    session_id: Mapped[int | None] = mapped_column(Integer)
    backup_id: Mapped[int | None] = mapped_column(Integer)                                   # cm_permission_backups.id: the copy that RESTORING reads
    status: Mapped[str] = mapped_column(String(10), default="locking", server_default="locking", nullable=False)
    original_permissions: Mapped[dict] = mapped_column(JSONB, nullable=False)                # a copy of the backup, for the page and the audit
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unlocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unlock_reason: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmFeedbackCount(Base):
    __tablename__ = "cm_feedback_counts"
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    learner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
