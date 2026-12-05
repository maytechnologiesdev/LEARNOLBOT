"""Channel and group management, Phase 5 tables: take-away assignments and the next-day review.

The document's `assignments`, `assignment_questions`, `assignment_requests`, `submissions` and `submission_answers` are cm_assignments,
cm_assignment_questions, cm_assignment_requests, cm_submissions and cm_submission_answers (the learner bot already owns plain names).
Extra columns are what the flow needs: the class day, the status, what the sizing and the selection were based on, the review, and the
bookkeeping that keeps every step from happening twice (the button post, the result message, the learner's statistics).

Privacy: a submission belongs to a learner and is shown to admins only. The group sees aggregates with their counts, never a name next to
a mistake.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow


class CmAssignment(Base):
    __tablename__ = "cm_assignments"
    __table_args__ = (UniqueConstraint("session_id", name="uq_cm_assignments_session"),
                      CheckConstraint("status IN ('draft','open','reviewed','cancelled')", name="status_valid"),
                      Index("ix_cm_assignments_chat_day", "chat_id", "day"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_sessions.id", ondelete="CASCADE"), nullable=False)     # the class it follows: one assignment per class
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)                                                              # the class's local date
    question_count: Mapped[int] = mapped_column(Integer, nullable=False)                                                 # what the size table asked for
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="draft", server_default="draft", nullable=False)
    accuracy: Mapped[float | None] = mapped_column(Float)                                                                # the class's per cent correct that chose the size
    plan: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)                                             # sizing, concepts and their weights, shortfall, summary of what was not reached
    regenerated: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    button_posts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)                    # part of the outbox key, so "post again" is a new message
    button_posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))                                          # no more answers (the review began)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)                                           # the aggregate result, for the dashboard
    weak_concepts: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)                                    # what the review passes to the topic selector
    used_for_day: Mapped[date | None] = mapped_column(Date)                                                              # the class day whose topic the weak concepts steered
    flag_reason: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    created_by: Mapped[str] = mapped_column(String(120), default="system", server_default="system", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmAssignmentQuestion(Base):
    __tablename__ = "cm_assignment_questions"
    __table_args__ = (UniqueConstraint("assignment_id", "position", name="uq_cm_assignment_questions_position"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    assignment_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_assignments.id", ondelete="CASCADE"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)                                                       # 0, 1, 2 ... the order learners see
    concept: Mapped[str] = mapped_column(String(80), nullable=False)
    type: Mapped[str] = mapped_column(String(24), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    options: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)                                           # empty = the learner types the answer
    correct_answer: Mapped[str] = mapped_column(Text, nullable=False)                                                    # the model answer shown in the review
    marking_rule: Mapped[str] = mapped_column(String(12), nullable=False)                                                # option_text | exact | accepted | keywords
    accepted: Mapped[list | dict] = mapped_column(JSONB, default=list, nullable=False)                                   # other accepted answers, or the keyword groups
    explanation: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    wrong_notes: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)                                      # a wrong option -> why it is wrong
    examples: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)                                          # extra examples for the review
    source: Mapped[str] = mapped_column(String(10), default="practice", server_default="practice", nullable=False)      # practice | lesson | class | manual


class CmAssignmentRequest(Base):
    __tablename__ = "cm_assignment_requests"
    assignment_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_assignments.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    learner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)                           # the numeric Telegram ID, as everywhere
    username_snapshot: Mapped[str | None] = mapped_column(String(64))                                                    # a changeable snapshot, for the admin's eyes only
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))                                       # NULL = tapped but the first question never reached them
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    last_error: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)


class CmSubmission(Base):
    __tablename__ = "cm_submissions"
    __table_args__ = (UniqueConstraint("assignment_id", "learner_id", name="uq_cm_submissions_learner"),
                      CheckConstraint("status IN ('in_progress','submitted','reviewed')", name="status_valid"),
                      Index("ix_cm_submissions_learner", "learner_id", "status"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    assignment_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_assignments.id", ondelete="CASCADE"), nullable=False)
    learner_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    answered_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)                  # questions answered (a skipped one is not answered)
    correct_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    incorrect_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    skipped_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    cursor: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)                          # the position of the next question to ask
    status: Mapped[str] = mapped_column(String(12), default="in_progress", server_default="in_progress", nullable=False)
    result_status: Mapped[str] = mapped_column(String(12), default="", server_default="", nullable=False)                # '' | sending | sent | unconfirmed | unreachable
    result_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stats_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))                                  # the learner's statistics were updated from this once
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmSubmissionAnswer(Base):
    __tablename__ = "cm_submission_answers"
    submission_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_submissions.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    question_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_assignment_questions.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    answer: Mapped[str | None] = mapped_column(Text)                                                                     # the option chosen or the text typed; NULL when skipped
    is_correct: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    skipped: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    answered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
