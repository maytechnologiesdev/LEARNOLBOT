"""Channel and group management, Phase 8 tables: reports, leaderboards, group analytics, retention and the deletion log.

The document's `reports` and `leaderboards` are cm_reports and cm_leaderboards (the learner bot already owns plain names). Five more tables hold what the flow needs: the run of one period
for one group (cm_report_runs) and its outbox to the group (cm_report_messages, each message sent at most once), the analytics of a period (cm_group_analytics: COUNTS ONLY, no
learner column, so it is what remains after the learner rows are purged), the retention runs (cm_retention_runs) and the deletion requests (cm_deletion_requests, the deletion log).

Privacy: a report belongs to a learner and is shown to that learner and to admins with the right to see it. cm_group_analytics has no learner anywhere in it.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utcnow


class CmReportRun(Base):
    __tablename__ = "cm_report_runs"
    __table_args__ = (UniqueConstraint("chat_id", "kind", "period_key", name="uq_cm_report_runs_period"),
                      CheckConstraint("kind IN ('week','month')", name="kind_valid"),
                      CheckConstraint("status IN ('planned','built','posted','late','failed','cancelled')", name="status_valid"),
                      Index("ix_cm_report_runs_chat_status", "chat_id", "status"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(5), nullable=False)
    period_key: Mapped[str] = mapped_column(String(10), nullable=False)                                            # 2026-W46 | 2026-11
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)                              # the report time of the day after the period ends (a UTC instant)
    status: Mapped[str] = mapped_column(String(10), default="planned", server_default="planned", nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)                  # bumped when the time changes, so the old time's jobs do nothing
    origin: Mapped[str] = mapped_column(String(8), default="auto", server_default="auto", nullable=False)
    participants: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    reports: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    flag_reason: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    built_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(120), default="system", server_default="system", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmReportMessage(Base):
    """The group's outbox for a run: one row per message, claimed before it is sent and never sent twice."""
    __tablename__ = "cm_report_messages"
    __table_args__ = (UniqueConstraint("run_id", "msg_key", name="uq_cm_report_messages_key"),
                      CheckConstraint("status IN ('pending','sending','sent','unconfirmed')", name="status_valid"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(Integer, ForeignKey("cm_report_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    msg_key: Mapped[str] = mapped_column(String(120), nullable=False)
    text: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending", nullable=False)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    error: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmReport(Base):
    """reports of the build document: one learner's report for one period of one group."""
    __tablename__ = "cm_reports"
    __table_args__ = (UniqueConstraint("chat_id", "learner_id", "period", "period_key", name="uq_cm_reports_learner_period"),
                      CheckConstraint("period IN ('week','month')", name="period_valid"),
                      CheckConstraint("status IN ('','sending','sent','unconfirmed','unreachable','skipped')", name="status_valid"),
                      Index("ix_cm_reports_learner", "learner_id"), Index("ix_cm_reports_run", "run_id"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    learner_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), nullable=False)
    period: Mapped[str] = mapped_column(String(5), nullable=False)                                                 # week | month
    accuracy: Mapped[float | None] = mapped_column(Float)                                                          # per cent
    strengths: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    weaknesses: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    # ---- added beyond the document
    run_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("cm_report_runs.id", ondelete="SET NULL"))
    period_key: Mapped[str] = mapped_column(String(10), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    answered: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    correct: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    username_snapshot: Mapped[str | None] = mapped_column(String(64))                                              # a changeable snapshot, for admins and the leaderboard
    record: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)                                      # by source, by concept, history, trend
    status: Mapped[str] = mapped_column(String(12), default="", server_default="", nullable=False)               # the private send: '' | sending | sent | unconfirmed | unreachable | skipped
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmLeaderboard(Base):
    """leaderboards of the build document: the ranked learners of a group for a period."""
    __tablename__ = "cm_leaderboards"
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    period: Mapped[str] = mapped_column(String(5), primary_key=True)
    period_key: Mapped[str] = mapped_column(String(10), primary_key=True)
    learner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    # ---- added beyond the document
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    answered: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    correct: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    accuracy: Mapped[float | None] = mapped_column(Float)
    username_snapshot: Mapped[str | None] = mapped_column(String(64))
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CmGroupAnalytics(Base):
    """The analytics of a group for a period. Counts, concepts, questions and days only: there is NO learner column and none inside `data`."""
    __tablename__ = "cm_group_analytics"
    __table_args__ = (UniqueConstraint("chat_id", "period", "period_key", name="uq_cm_group_analytics_period"),
                      CheckConstraint("period IN ('week','month')", name="period_valid"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("cm_chats.chat_id", ondelete="CASCADE"), nullable=False)
    period: Mapped[str] = mapped_column(String(5), nullable=False)
    period_key: Mapped[str] = mapped_column(String(10), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    data: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    source_purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))                              # the learners' rows behind it were removed by retention: this is now the only record


class CmRetentionRun(Base):
    __tablename__ = "cm_retention_runs"
    __table_args__ = (CheckConstraint("status IN ('running','done','failed')", name="status_valid"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)                                                  # scheduled | manual
    actor: Mapped[str] = mapped_column(String(120), default="bot", server_default="bot", nullable=False)
    status: Mapped[str] = mapped_column(String(8), default="running", server_default="running", nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    detail: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)                                      # totals and, per group, the cutoff and what was removed
    error: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)


class CmDeletionRequest(Base):
    """The deletion log. It keeps the learner's Telegram ID (and nothing else about them) so that a restored backup can be cleaned again."""
    __tablename__ = "cm_deletion_requests"
    __table_args__ = (CheckConstraint("status IN ('pending','done','failed')", name="status_valid"),
                      CheckConstraint("source IN ('learner','admin')", name="source_valid"),
                      Index("ix_cm_deletion_requests_learner", "learner_id", "status"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    learner_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    chat_id: Mapped[int | None] = mapped_column(BigInteger)                                                        # NULL = every group
    source: Mapped[str] = mapped_column(String(8), nullable=False)
    requested_by: Mapped[str] = mapped_column(String(120), default="", server_default="", nullable=False)
    status: Mapped[str] = mapped_column(String(8), default="pending", server_default="pending", nullable=False)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    counts: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    notice_status: Mapped[str] = mapped_column(String(12), default="", server_default="", nullable=False)
