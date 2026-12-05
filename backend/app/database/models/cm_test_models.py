"""Channel and group management, Phase 7 tables: the Saturday mock test and the three-weekly examination.

The document's `tests`, `test_questions` and `test_attempts` are cm_tests, cm_test_questions and cm_test_attempts (the learner bot already owns plain names).
Three more tables hold what the flow needs and the document does not list: the answers of an attempt (cm_test_answers), who tapped the button and whether the
first question reached them (cm_test_requests, as for the take-away) and the group's outbox (cm_test_messages: the announcements, the button, the summary and
the leaderboard, each sent at most once).

Privacy: an attempt belongs to a learner and is shown to admins only. The group sees aggregates with their counts, and the leaderboard (score only, never a mistake).
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow

_STATUS = "status IN ('planned','draft','ready','open','closed','released','cancelled','missed')"


class CmTest(Base):
    """tests of the build document: one mock test or examination of one group."""
    __tablename__ = "cm_tests"
    __table_args__ = (CheckConstraint("kind IN ('mock','exam')", name="kind_valid"), CheckConstraint(_STATUS, name="status_valid"),
                      Index("ix_cm_tests_chat_status", "chat_id", "status"),
                      Index("uq_cm_tests_live_day", "chat_id", "kind", "local_date", unique=True, postgresql_where=text("status <> 'cancelled'")))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(4), nullable=False)                                                   # mock | exam
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), nullable=False)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)                      # when the test opens (a UTC instant)
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False)                                         # the timer of ONE attempt, from the learner's start
    pass_mark: Mapped[int] = mapped_column(Integer, nullable=False)                                                # per cent
    status: Mapped[str] = mapped_column(String(10), default="planned", server_default="planned", nullable=False)
    window_closes_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)                    # nobody can start after this (a missed test is taken before it)
    # ---- added beyond the document
    local_date: Mapped[date] = mapped_column(Date, nullable=False)                                                 # the group's local date of scheduled_for (one test of a kind per day)
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)                  # bumped when the time changes, so the old time's jobs do nothing
    question_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)           # what the settings asked for
    origin: Mapped[str] = mapped_column(String(8), default="auto", server_default="auto", nullable=False)          # auto (the planner) | manual (an admin)
    allow_retake: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    retake_learners: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)                             # learners an admin allowed one more attempt
    plan: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)                                        # how the questions were chosen: cycle, sections, concepts, weights, shortfall
    results: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)                                     # the aggregate, for the dashboard
    weak_concepts: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)                               # what the results tell the topic selector
    weak_used_for_day: Mapped[date | None] = mapped_column(Date)                                                    # the class day whose topic they steered
    flag_reason: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(120), default="system", server_default="system", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmTestQuestion(Base):
    """test_questions of the build document. The same shape as an assignment question (every question has a marking rule and an explanation)."""
    __tablename__ = "cm_test_questions"
    __table_args__ = (UniqueConstraint("test_id", "position", name="uq_cm_test_questions_position"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    test_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_tests.id", ondelete="CASCADE"), nullable=False)
    section: Mapped[str] = mapped_column(String(80), nullable=False)
    concept: Mapped[str] = mapped_column(String(80), nullable=False)
    type: Mapped[str] = mapped_column(String(24), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    options: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)                                     # empty = the learner types the answer
    correct_answer: Mapped[str] = mapped_column(Text, nullable=False)
    marking_rule: Mapped[str] = mapped_column(String(12), nullable=False)                                          # option_text | exact | accepted | keywords
    # ---- added beyond the document
    position: Mapped[int] = mapped_column(Integer, nullable=False)                                                 # 0, 1, 2 ... the order learners see
    accepted: Mapped[list | dict] = mapped_column(JSONB, default=list, nullable=False)
    explanation: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    wrong_notes: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    examples: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    source: Mapped[str] = mapped_column(String(10), default="practice", server_default="practice", nullable=False)  # practice | lesson | class | manual
    week: Mapped[int | None] = mapped_column(Integer)                                                              # which week of the cycle the idea was taught (exam sections)


class CmTestRequest(Base):
    __tablename__ = "cm_test_requests"
    test_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_tests.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    learner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    username_snapshot: Mapped[str | None] = mapped_column(String(64))                                              # a changeable snapshot
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))                                 # NULL = tapped but the first question never reached them
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    last_error: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)


class CmTestAttempt(Base):
    """test_attempts of the build document: one learner's sitting of one test."""
    __tablename__ = "cm_test_attempts"
    __table_args__ = (UniqueConstraint("test_id", "learner_id", "attempt_no", name="uq_cm_test_attempts_learner"),
                      CheckConstraint("status IN ('in_progress','submitted','expired','stopped')", name="status_valid"),
                      Index("ix_cm_test_attempts_learner", "learner_id", "status"), Index("ix_cm_test_attempts_deadline", "status", "deadline_at"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    test_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_tests.id", ondelete="CASCADE"), nullable=False)
    learner_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    score: Mapped[float | None] = mapped_column(Float)                                                             # per cent of ALL the test's questions (an unanswered one is wrong)
    section_scores: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)                              # section -> {correct, total}
    status: Mapped[str] = mapped_column(String(12), default="in_progress", server_default="in_progress", nullable=False)   # in_progress | submitted | expired (timer) | stopped (an admin)
    # ---- added beyond the document
    attempt_no: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    username_snapshot: Mapped[str | None] = mapped_column(String(64))                                              # for the leaderboard and the admin's eyes
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)                         # started_at + the test's duration: the timer
    cursor: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)                    # the position of the next question to ask
    answered_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    correct_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    skipped_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    concept_scores: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)                              # concept -> {answers, correct}
    passed: Mapped[bool | None] = mapped_column(Boolean)
    seconds_taken: Mapped[int | None] = mapped_column(Integer)
    notice_status: Mapped[str] = mapped_column(String(12), default="", server_default="", nullable=False)          # the score shown at once: '' | sending | sent | unconfirmed | unreachable
    result_status: Mapped[str] = mapped_column(String(12), default="", server_default="", nullable=False)         # the released report: '' | sending | sent | unconfirmed | unreachable
    result_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stats_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))                            # the learner's statistics were updated from this once
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmTestAnswer(Base):
    __tablename__ = "cm_test_answers"
    attempt_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_test_attempts.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    question_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_test_questions.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    answer: Mapped[str | None] = mapped_column(Text)                                                               # the option chosen or the text typed; NULL when skipped
    is_correct: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    skipped: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    answered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmTestMessage(Base):
    """The group's outbox for a test: one row per message, claimed before it is sent and never sent twice (same rule as the session outbox)."""
    __tablename__ = "cm_test_messages"
    __table_args__ = (UniqueConstraint("test_id", "msg_key", name="uq_cm_test_messages_key"),
                      CheckConstraint("status IN ('pending','sending','sent','unconfirmed')", name="status_valid"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    test_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_tests.id", ondelete="CASCADE"), nullable=False, index=True)
    msg_key: Mapped[str] = mapped_column(String(120), nullable=False)                                              # r{revision}.ann24, r{revision}.open, summary, ...
    text: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)                                     # {"button": {"text", "url"}} on the last piece
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending", nullable=False)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    error: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
