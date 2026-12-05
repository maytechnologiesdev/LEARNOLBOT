"""SQL side of Phase 8: the flows' repository (a mixin the class repository inherits), what the bot calls for a learner, the Reports and Data page operations and the numbers for
the Overview.

Every dashboard operation checks the role (app/cm/roles.py) and writes an audit entry, exactly like test_store.py. Every repository method ends its transaction, so a worker never
sits on an open one while it waits for Telegram. NOT RUN in the build sandbox (no PostgreSQL or SQLAlchemy there): tests/test_cm8_db.py covers it.
"""
from __future__ import annotations

import asyncio
import csv
import io
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Date, case, cast, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.administration.audit import audit
from app.cm import group_rules, roles, store
from app.cm import report_flow as flow
from app.cm import report_rules as RR
from app.cm import retention_flow as rflow
from app.cm import settings_layers as layers
from app.cm.channel_rules import local_today, post_instant
from app.cm.session_flow import PieceInfo
from app.core.errors import ValidationFailure
from app.database.models import CmChat, CmGroupSettings, CmLearnerStat, CmQuestion, CmSession
from app.database.models.cm_assign_models import CmAssignment, CmAssignmentQuestion, CmAssignmentRequest, CmSubmission, CmSubmissionAnswer
from app.database.models.cm_class_models import CmFeedbackCount
from app.database.models.cm_models import CmActivity, CmAlert, CmJob
from app.database.models.cm_report_models import (CmDeletionRequest, CmGroupAnalytics, CmLeaderboard, CmReport, CmReportMessage, CmReportRun, CmRetentionRun)
from app.database.models.cm_session_models import CmResponse
from app.database.models.cm_test_models import CmTest, CmTestAnswer, CmTestAttempt, CmTestQuestion, CmTestRequest
from app.database.session import sync_session

REPORT_SETTING_KEYS = ("schedule.group.report_time", "report.enabled", "report.week.enabled", "report.month.enabled", "report.private", "report.post_group", "report.catchup_hours",
                       "report.history_periods", "report.concepts_shown", "leaderboard.display", "leaderboard.basis", "leaderboard.size", "leaderboard.min_answers")
SETTING_LABELS = {
    "schedule.group.report_time": "Report time (HH:MM; empty = no reports are made)", "report.enabled": "Reports on", "report.week.enabled": "Weekly reports on",
    "report.month.enabled": "Monthly reports on", "report.private": "Send each learner their private report", "report.post_group": "Post the review and leaderboard in the group",
    "report.catchup_hours": "A report built later than this (hours) is not sent by itself", "report.history_periods": "Earlier periods in a learner's report",
    "report.concepts_shown": "Ideas to revise shown in the group post", "leaderboard.display": "Leaderboard (names, ranks or off)", "leaderboard.basis": "Leaderboard ranks by (correct or accuracy)",
    "leaderboard.size": "Leaderboard size", "leaderboard.min_answers": "Accuracy leaderboard: fewest answers to be listed"}


def _zone_day(col, tz: str):
    """The group's local date of a timestamp column."""
    return cast(func.timezone(tz, col), Date)


# ================================================================ row -> view
def _run(r: CmReportRun) -> flow.RunInfo:
    return flow.RunInfo(r.id, r.chat_id, r.kind, r.period_key, r.period_start, r.period_end, r.due_at, r.status, r.revision, r.origin, r.participants, r.reports, r.built_at, r.posted_at, r.flag_reason)


def _rep(r: CmReport) -> flow.ReportRow:
    return flow.ReportRow(r.id, r.run_id, r.chat_id, r.learner_id, r.username_snapshot, r.period, r.period_key, r.period_start, r.period_end, r.answered, r.correct, r.accuracy,
                          tuple(r.strengths or ()), tuple(r.weaknesses or ()), dict(r.record or {}), r.status)


def _del(r: CmDeletionRequest) -> rflow.DeletionInfo:
    return rflow.DeletionInfo(r.id, r.learner_id, r.chat_id, r.source, r.requested_by, r.status, r.requested_at, r.completed_at, dict(r.counts or {}), r.notice_status)


# ================================================================ the flows' repository
class SqlReportMixin:
    """report_flow's and retention_flow's repository on a session. Mixed into class_store.SqlClassRepo (the worker) and SqlReportRepo (the bot and the pages)."""
    reports_supported = True

    # ---- the numbers
    def _tallies(self, chat_id, start, end, tz, learner=None):
        out: list[RR.Tally] = []
        d1 = _zone_day(CmResponse.answered_at, tz)
        q = (select(CmResponse.learner_id, d1, CmQuestion.concept, func.count(), func.sum(case((CmResponse.is_correct.is_(True), 1), else_=0)))
             .join(CmQuestion, CmQuestion.id == CmResponse.question_id).join(CmSession, CmSession.id == CmQuestion.session_id)
             .where(CmSession.chat_id == chat_id, CmResponse.skipped.is_(False), d1 >= start, d1 <= end).group_by(CmResponse.learner_id, d1, CmQuestion.concept))
        if learner is not None:
            q = q.where(CmResponse.learner_id == learner)
        out += [RR.Tally(int(a), b, "class", c, int(n), int(ok or 0)) for a, b, c, n, ok in self.s.execute(q).all()]
        d2 = _zone_day(CmSubmissionAnswer.answered_at, tz)
        q = (select(CmSubmission.learner_id, d2, CmAssignmentQuestion.concept, func.count(), func.sum(case((CmSubmissionAnswer.is_correct.is_(True), 1), else_=0)))
             .join(CmSubmission, CmSubmission.id == CmSubmissionAnswer.submission_id).join(CmAssignment, CmAssignment.id == CmSubmission.assignment_id)
             .join(CmAssignmentQuestion, CmAssignmentQuestion.id == CmSubmissionAnswer.question_id)
             .where(CmAssignment.chat_id == chat_id, CmSubmissionAnswer.skipped.is_(False), d2 >= start, d2 <= end).group_by(CmSubmission.learner_id, d2, CmAssignmentQuestion.concept))
        if learner is not None:
            q = q.where(CmSubmission.learner_id == learner)
        out += [RR.Tally(int(a), b, "takeaway", c, int(n), int(ok or 0)) for a, b, c, n, ok in self.s.execute(q).all()]
        d3 = _zone_day(CmTestAnswer.answered_at, tz)
        q = (select(CmTestAttempt.learner_id, d3, CmTestQuestion.concept, func.count(), func.sum(case((CmTestAnswer.is_correct.is_(True), 1), else_=0)))
             .join(CmTestAttempt, CmTestAttempt.id == CmTestAnswer.attempt_id).join(CmTest, CmTest.id == CmTestAttempt.test_id)
             .join(CmTestQuestion, CmTestQuestion.id == CmTestAnswer.question_id)
             .where(CmTest.chat_id == chat_id, CmTestAnswer.skipped.is_(False), d3 >= start, d3 <= end).group_by(CmTestAttempt.learner_id, d3, CmTestQuestion.concept))
        if learner is not None:
            q = q.where(CmTestAttempt.learner_id == learner)
        out += [RR.Tally(int(a), b, "test", c, int(n), int(ok or 0)) for a, b, c, n, ok in self.s.execute(q).all()]
        self.s.commit()
        return out

    def tallies(self, chat_id, start, end, tz):
        return self._tallies(chat_id, start, end, tz)

    def learner_tallies(self, chat_id, learner_id, start, end, tz):
        return self._tallies(chat_id, start, end, tz, learner_id)

    def question_rows(self, chat_id, start, end, tz):
        out: list[RR.QRow] = []
        d1 = _zone_day(CmQuestion.sent_at, tz)
        for r in self.s.execute(select(CmQuestion.id, CmQuestion.concept, CmQuestion.text, CmQuestion.responders, CmQuestion.correct_count, CmQuestion.correct_answer)
                                .join(CmSession, CmSession.id == CmQuestion.session_id)
                                .where(CmSession.chat_id == chat_id, CmQuestion.responders > 0, d1 >= start, d1 <= end)).all():
            out.append(RR.QRow("class", r[0], r[1], r[2], int(r[3]), int(r[4]), r[5]))
        d2 = _zone_day(CmSubmissionAnswer.answered_at, tz)
        for r in self.s.execute(select(CmAssignmentQuestion.id, CmAssignmentQuestion.concept, CmAssignmentQuestion.text, CmAssignmentQuestion.correct_answer, func.count(),
                                       func.sum(case((CmSubmissionAnswer.is_correct.is_(True), 1), else_=0)))
                                .join(CmSubmissionAnswer, CmSubmissionAnswer.question_id == CmAssignmentQuestion.id).join(CmSubmission, CmSubmission.id == CmSubmissionAnswer.submission_id)
                                .join(CmAssignment, CmAssignment.id == CmSubmission.assignment_id)
                                .where(CmAssignment.chat_id == chat_id, CmSubmissionAnswer.skipped.is_(False), d2 >= start, d2 <= end)
                                .group_by(CmAssignmentQuestion.id, CmAssignmentQuestion.concept, CmAssignmentQuestion.text, CmAssignmentQuestion.correct_answer)).all():
            out.append(RR.QRow("takeaway", r[0], r[1], r[2], int(r[4]), int(r[5] or 0), r[3]))
        d3 = _zone_day(CmTestAnswer.answered_at, tz)
        for r in self.s.execute(select(CmTestQuestion.id, CmTestQuestion.concept, CmTestQuestion.text, CmTestQuestion.correct_answer, func.count(),
                                       func.sum(case((CmTestAnswer.is_correct.is_(True), 1), else_=0)))
                                .join(CmTestAnswer, CmTestAnswer.question_id == CmTestQuestion.id).join(CmTest, CmTest.id == CmTestQuestion.test_id)
                                .where(CmTest.chat_id == chat_id, CmTestAnswer.skipped.is_(False), d3 >= start, d3 <= end)
                                .group_by(CmTestQuestion.id, CmTestQuestion.concept, CmTestQuestion.text, CmTestQuestion.correct_answer)).all():
            out.append(RR.QRow("test", r[0], r[1], r[2], int(r[4]), int(r[5] or 0), r[3]))
        self.s.commit()
        return out

    def answers_count(self, chat_id, start, end):
        tz = self.chat_tz(chat_id)
        return sum(t.answered for t in self._tallies(chat_id, start, end, tz))

    def chat_tz(self, chat_id):
        v = self.s.scalar(select(CmChat.timezone).where(CmChat.chat_id == chat_id))
        self.s.commit()
        return v if layers.valid_timezone(v) else "UTC"

    def past_points(self, chat_id, kind, before_start, limit):
        rows = self.s.execute(select(CmReport.learner_id, CmReport.period_key, CmReport.answered, CmReport.accuracy)
                              .where(CmReport.chat_id == chat_id, CmReport.period == kind, CmReport.period_end < before_start).order_by(CmReport.period_end)).all()
        out: dict[int, list[RR.Point]] = {}
        for lid, key, n, acc in rows:
            out.setdefault(int(lid), []).append(RR.Point(key, int(n), acc))
        self.s.commit()
        return {k: v[-max(1, int(limit)):] for k, v in out.items()}

    def names(self, chat_id, ids):
        if not ids:
            return {}
        out: dict[int, str | None] = {}
        for lid, name in self.s.execute(select(CmTestRequest.learner_id, CmTestRequest.username_snapshot).join(CmTest, CmTest.id == CmTestRequest.test_id)
                                        .where(CmTest.chat_id == chat_id, CmTestRequest.learner_id.in_(ids)).order_by(CmTestRequest.requested_at)).all():
            out[int(lid)] = name
        for lid, name in self.s.execute(select(CmLearnerStat.learner_id, CmLearnerStat.username_snapshot).where(CmLearnerStat.chat_id == chat_id, CmLearnerStat.learner_id.in_(ids))).all():
            if name:
                out[int(lid)] = name
        self.s.commit()
        return out

    def learner_groups(self, learner_id):
        rows = self.s.execute(select(CmChat.chat_id, CmChat.title, CmChat.timezone).join(CmLearnerStat, CmLearnerStat.chat_id == CmChat.chat_id)
                              .where(CmLearnerStat.learner_id == learner_id).order_by(CmChat.chat_id)).all()
        self.s.commit()
        return [(int(c), t, z) for c, t, z in rows]

    # ---- runs
    def run(self, run_id):
        r = self.s.get(CmReportRun, run_id, populate_existing=True)
        out = _run(r) if r is not None else None
        self.s.commit()
        return out

    def run_for(self, chat_id, kind, key):
        r = self.s.scalar(select(CmReportRun).where(CmReportRun.chat_id == chat_id, CmReportRun.kind == kind, CmReportRun.period_key == key))
        out = _run(r) if r is not None else None
        self.s.commit()
        return out

    def live_runs(self, chat_id):
        out = [_run(r) for r in self.s.scalars(select(CmReportRun).where(CmReportRun.chat_id == chat_id, CmReportRun.status == "planned").order_by(CmReportRun.due_at))]
        self.s.commit()
        return out

    def create_run(self, chat_id, p, due, origin, actor, now):
        stmt = pg_insert(CmReportRun).values(chat_id=chat_id, kind=p.kind, period_key=p.key, period_start=p.start, period_end=p.end, due_at=due, status="planned", origin=origin,
                                             created_by=actor[:120], created_at=now, updated_at=now)
        row = self.s.execute(stmt.on_conflict_do_nothing(index_elements=[CmReportRun.chat_id, CmReportRun.kind, CmReportRun.period_key]).returning(CmReportRun.id)).first()
        created = row is not None
        rid = row[0] if created else self.s.scalar(select(CmReportRun.id).where(CmReportRun.chat_id == chat_id, CmReportRun.kind == p.kind, CmReportRun.period_key == p.key))
        if created:
            self.log(chat_id, "report.run_created", {"run": rid, "kind": p.kind, "key": p.key, "origin": origin})
        self.s.commit()
        return rid, created

    def move_run(self, run_id, due, now):
        self.s.execute(update(CmReportRun).where(CmReportRun.id == run_id, CmReportRun.status == "planned").values(due_at=due, revision=CmReportRun.revision + 1, updated_at=now))
        self.s.commit()

    def set_run_posted(self, run_id, now):
        self.s.execute(update(CmReportRun).where(CmReportRun.id == run_id, CmReportRun.status.in_(("built", "late", "posted"))).values(status="posted", posted_at=now, updated_at=now))
        self.s.commit()

    def store_build(self, run_id, reports, names, entries, analytics, status, now):
        """One transaction: the learners' reports (a report already sent is never overwritten), the leaderboard, the analytics and the run's new state."""
        run = self.s.get(CmReportRun, run_id, with_for_update=True)
        for r in reports:
            vals = dict(learner_id=r.learner, chat_id=run.chat_id, period=run.kind, accuracy=r.accuracy, strengths=list(r.strengths), weaknesses=list(r.weaknesses), generated_at=now, run_id=run.id,
                        period_key=run.period_key, period_start=run.period_start, period_end=run.period_end, answered=r.answered, correct=r.correct,
                        username_snapshot=(names.get(r.learner) or "")[:64] or None, record=r.to_record(), status="", updated_at=now)
            stmt = pg_insert(CmReport).values(**vals)
            update_set = {k: v for k, v in vals.items() if k not in ("learner_id", "chat_id", "period", "period_key", "status")}
            self.s.execute(stmt.on_conflict_do_update(index_elements=[CmReport.chat_id, CmReport.learner_id, CmReport.period, CmReport.period_key], set_=update_set,
                                                      where=CmReport.status.in_(("", "skipped"))))
        self.s.execute(delete(CmLeaderboard).where(CmLeaderboard.chat_id == run.chat_id, CmLeaderboard.period == run.kind, CmLeaderboard.period_key == run.period_key))
        for e in entries:
            self.s.add(CmLeaderboard(chat_id=run.chat_id, period=run.kind, period_key=run.period_key, learner_id=e.learner, score=e.score, rank=e.rank, period_end=run.period_end,
                                     answered=e.answered, correct=e.correct, accuracy=e.accuracy, username_snapshot=(names.get(e.learner) or "")[:64] or None, computed_at=now))
        self._upsert_analytics(run.chat_id, run.kind, run.period_key, run.period_start, run.period_end, analytics, now)
        run.participants, run.reports = int(analytics["participants"]), len(reports)
        run.status = "posted" if run.status == "posted" else status
        run.built_at, run.updated_at = now, now
        self.s.commit()

    # ---- the analytics
    def analytics(self, chat_id, kind, key):
        r = self.s.scalar(select(CmGroupAnalytics.data).where(CmGroupAnalytics.chat_id == chat_id, CmGroupAnalytics.period == kind, CmGroupAnalytics.period_key == key))
        out = dict(r) if r is not None else None
        self.s.commit()
        return out

    def _upsert_analytics(self, chat_id, kind, key, start, end, data, now):
        stmt = pg_insert(CmGroupAnalytics).values(chat_id=chat_id, period=kind, period_key=key, period_start=start, period_end=end, data=data, generated_at=now)
        self.s.execute(stmt.on_conflict_do_update(index_elements=[CmGroupAnalytics.chat_id, CmGroupAnalytics.period, CmGroupAnalytics.period_key],
                                                  set_={"data": data, "generated_at": now}, where=CmGroupAnalytics.source_purged_at.is_(None)))

    def save_analytics(self, chat_id, p, data, now):
        self._upsert_analytics(chat_id, p.kind, p.key, p.start, p.end, data, now)
        self.s.commit()

    def leaderboard(self, chat_id, kind, key):
        rows = list(self.s.scalars(select(CmLeaderboard).where(CmLeaderboard.chat_id == chat_id, CmLeaderboard.period == kind, CmLeaderboard.period_key == key)
                                   .order_by(CmLeaderboard.rank, CmLeaderboard.learner_id)))
        entries = [RR.Entry(r.rank, r.learner_id, r.score, r.answered, r.correct, r.accuracy or 0.0) for r in rows]
        names = {r.learner_id: r.username_snapshot for r in rows}
        self.s.commit()
        return entries, names

    # ---- private reports
    def report_ids(self, run_id, statuses):
        out = list(self.s.scalars(select(CmReport.id).where(CmReport.run_id == run_id, CmReport.status.in_(tuple(statuses))).order_by(CmReport.id)))
        self.s.commit()
        return out

    def claim_report(self, report_id):
        n = self.s.execute(update(CmReport).where(CmReport.id == report_id, CmReport.status.in_(("", "skipped"))).values(status="sending", updated_at=store.now_utc())).rowcount or 0
        r = self.s.get(CmReport, report_id, populate_existing=True) if n else None
        out = _rep(r) if r is not None else None
        self.s.commit()
        return out

    def mark_report(self, report_id, status, now):
        vals: dict[str, Any] = {"status": status, "updated_at": now}
        if status == "sent":
            vals["sent_at"] = now
        self.s.execute(update(CmReport).where(CmReport.id == report_id).values(**vals))
        self.s.commit()

    # ---- the group's outbox
    def report_piece(self, run_id, key, text_, payload):
        self.s.execute(pg_insert(CmReportMessage).values(run_id=run_id, msg_key=key, text=text_, payload=payload, status="pending")
                       .on_conflict_do_nothing(index_elements=[CmReportMessage.run_id, CmReportMessage.msg_key]))
        r = self.s.scalar(select(CmReportMessage).where(CmReportMessage.run_id == run_id, CmReportMessage.msg_key == key))
        out = PieceInfo(r.id, r.msg_key, "text", r.text, dict(r.payload), r.status)
        self.s.commit()
        return out

    def claim_report_piece(self, piece_id):
        n = self.s.execute(update(CmReportMessage).where(CmReportMessage.id == piece_id, CmReportMessage.status == "pending").values(status="sending")).rowcount or 0
        self.s.commit()
        return n > 0

    def mark_report_piece(self, piece_id, status, *, message_id=None, error=""):
        vals: dict[str, Any] = {"status": status, "error": error[:300]}
        if message_id is not None:
            vals["message_id"] = message_id
        if status == "sent":
            vals["sent_at"] = store.now_utc()
        self.s.execute(update(CmReportMessage).where(CmReportMessage.id == piece_id).values(**vals))
        self.s.commit()

    # ---- retention
    def retention_chats(self):
        rows = self.s.execute(select(CmChat.chat_id, CmChat.timezone).where(CmChat.type.in_(group_rules.GROUP_TYPES)).order_by(CmChat.chat_id)).all()
        self.s.commit()
        return [(int(c), z) for c, z in rows]

    def oldest_day(self, chat_id, tz):
        firsts = [
            self.s.scalar(select(func.min(CmResponse.answered_at)).join(CmQuestion, CmQuestion.id == CmResponse.question_id).join(CmSession, CmSession.id == CmQuestion.session_id).where(CmSession.chat_id == chat_id)),
            self.s.scalar(select(func.min(CmSubmissionAnswer.answered_at)).join(CmSubmission, CmSubmission.id == CmSubmissionAnswer.submission_id)
                          .join(CmAssignment, CmAssignment.id == CmSubmission.assignment_id).where(CmAssignment.chat_id == chat_id)),
            self.s.scalar(select(func.min(CmTestAnswer.answered_at)).join(CmTestAttempt, CmTestAttempt.id == CmTestAnswer.attempt_id).join(CmTest, CmTest.id == CmTestAttempt.test_id).where(CmTest.chat_id == chat_id))]
        self.s.commit()
        firsts = [f for f in firsts if f is not None]
        return min(firsts).astimezone(ZoneInfo(tz)).date() if firsts else None

    def purge(self, chat_id, cutoff_day, tz, now):
        cut = post_instant(cutoff_day, "00:00", tz)
        c: dict[str, int] = {}

        def n(stmt):
            return int(self.s.execute(stmt).rowcount or 0)
        c["responses"] = n(delete(CmResponse).where(CmResponse.id.in_(select(CmResponse.id).join(CmQuestion, CmQuestion.id == CmResponse.question_id)
                                                                     .join(CmSession, CmSession.id == CmQuestion.session_id).where(CmSession.chat_id == chat_id, CmResponse.answered_at < cut))))
        asg = select(CmAssignment.id).where(CmAssignment.chat_id == chat_id)
        c["submissions"] = n(delete(CmSubmission).where(CmSubmission.assignment_id.in_(asg), func.coalesce(CmSubmission.submitted_at, CmSubmission.started_at) < cut))
        c["assignment_requests"] = n(delete(CmAssignmentRequest).where(CmAssignmentRequest.assignment_id.in_(asg), CmAssignmentRequest.requested_at < cut))
        tst = select(CmTest.id).where(CmTest.chat_id == chat_id)
        c["test_attempts"] = n(delete(CmTestAttempt).where(CmTestAttempt.test_id.in_(tst), CmTestAttempt.started_at < cut, CmTestAttempt.status != "in_progress"))
        c["test_requests"] = n(delete(CmTestRequest).where(CmTestRequest.test_id.in_(tst), CmTestRequest.requested_at < cut))
        c["learner_stats"] = n(delete(CmLearnerStat).where(CmLearnerStat.chat_id == chat_id, CmLearnerStat.updated_at < cut))
        c["reports"] = n(delete(CmReport).where(CmReport.chat_id == chat_id, CmReport.period_end < cutoff_day))
        c["leaderboards"] = n(delete(CmLeaderboard).where(CmLeaderboard.chat_id == chat_id, CmLeaderboard.period_end < cutoff_day))
        c["activity"] = n(delete(CmActivity).where(CmActivity.chat_id == chat_id, CmActivity.at < cut))
        c["jobs"] = n(delete(CmJob).where(CmJob.chat_id == chat_id, CmJob.status.in_(("done", "cancelled", "dead")), CmJob.run_at < cut))
        c["alerts"] = n(delete(CmAlert).where(CmAlert.chat_id == chat_id, CmAlert.status == "resolved", CmAlert.resolved_at < cut))
        self.s.commit()
        return c

    def purge_global(self, cutoff_day, now):
        cut = post_instant(cutoff_day, "00:00", "UTC")
        c = {"activity": int(self.s.execute(delete(CmActivity).where(CmActivity.chat_id.is_(None), CmActivity.at < cut)).rowcount or 0),
             "jobs": int(self.s.execute(delete(CmJob).where(CmJob.chat_id.is_(None), CmJob.status.in_(("done", "cancelled", "dead")), CmJob.run_at < cut)).rowcount or 0),
             "alerts": int(self.s.execute(delete(CmAlert).where(CmAlert.chat_id.is_(None), CmAlert.status == "resolved", CmAlert.resolved_at < cut)).rowcount or 0)}
        self.s.commit()
        return c

    def mark_source_purged(self, chat_id, cutoff_day, now):
        self.s.execute(update(CmGroupAnalytics).where(CmGroupAnalytics.chat_id == chat_id, CmGroupAnalytics.period_end < cutoff_day, CmGroupAnalytics.source_purged_at.is_(None))
                       .values(source_purged_at=now))
        self.s.commit()

    def start_retention(self, kind, actor, now):
        r = CmRetentionRun(kind=kind, actor=actor[:120], status="running", started_at=now, detail={})
        self.s.add(r)
        self.s.flush()
        rid = r.id
        self.s.commit()
        return rid

    def finish_retention(self, run_id, status, detail, error, now):
        self.s.execute(update(CmRetentionRun).where(CmRetentionRun.id == run_id).values(status=status, detail=detail, error=error, finished_at=now))
        self.s.commit()

    # ---- deletion
    def open_deletion(self, learner_id, chat_id):
        q = select(CmDeletionRequest).where(CmDeletionRequest.learner_id == learner_id, CmDeletionRequest.status == "pending")
        q = q.where(CmDeletionRequest.chat_id.is_(None) if chat_id is None else CmDeletionRequest.chat_id == chat_id)
        r = self.s.scalar(q.limit(1))
        out = _del(r) if r is not None else None
        self.s.commit()
        return out

    def create_deletion(self, learner_id, chat_id, source, requested_by, now):
        r = CmDeletionRequest(learner_id=learner_id, chat_id=chat_id, source=source, requested_by=requested_by, status="pending", requested_at=now, counts={})
        self.s.add(r)
        self.s.flush()
        rid = r.id
        self.s.commit()
        return rid

    def deletion(self, request_id):
        r = self.s.get(CmDeletionRequest, request_id, populate_existing=True)
        out = _del(r) if r is not None else None
        self.s.commit()
        return out

    def done_deletions(self):
        out = [_del(r) for r in self.s.scalars(select(CmDeletionRequest).where(CmDeletionRequest.status == "done").order_by(CmDeletionRequest.id))]
        self.s.commit()
        return out

    def _erase(self, learner_id, chat_id, before):
        """Delete one learner's records (everywhere, or in one group), optionally only those made at or before `before`. Returns how many rows went from each table."""
        def n(stmt):
            return int(self.s.execute(stmt).rowcount or 0)

        def upto(col):
            return [col <= before] if before is not None else []
        c: dict[str, int] = {}
        rq = select(CmResponse.id).join(CmQuestion, CmQuestion.id == CmResponse.question_id).join(CmSession, CmSession.id == CmQuestion.session_id).where(CmResponse.learner_id == learner_id, *upto(CmResponse.answered_at))
        if chat_id is not None:
            rq = rq.where(CmSession.chat_id == chat_id)
        c["responses"] = n(delete(CmResponse).where(CmResponse.id.in_(rq)))
        asg = select(CmAssignment.id) if chat_id is None else select(CmAssignment.id).where(CmAssignment.chat_id == chat_id)
        c["submissions"] = n(delete(CmSubmission).where(CmSubmission.learner_id == learner_id, CmSubmission.assignment_id.in_(asg), *upto(CmSubmission.started_at)))
        c["assignment_requests"] = n(delete(CmAssignmentRequest).where(CmAssignmentRequest.learner_id == learner_id, CmAssignmentRequest.assignment_id.in_(asg), *upto(CmAssignmentRequest.requested_at)))
        tst = select(CmTest.id) if chat_id is None else select(CmTest.id).where(CmTest.chat_id == chat_id)
        c["test_attempts"] = n(delete(CmTestAttempt).where(CmTestAttempt.learner_id == learner_id, CmTestAttempt.test_id.in_(tst), *upto(CmTestAttempt.started_at)))
        c["test_requests"] = n(delete(CmTestRequest).where(CmTestRequest.learner_id == learner_id, CmTestRequest.test_id.in_(tst), *upto(CmTestRequest.requested_at)))
        for key, model, col in (("learner_stats", CmLearnerStat, CmLearnerStat.updated_at), ("reports", CmReport, CmReport.generated_at), ("leaderboards", CmLeaderboard, CmLeaderboard.computed_at)):
            stmt = delete(model).where(model.learner_id == learner_id, *upto(col))
            c[key] = n(stmt.where(model.chat_id == chat_id) if chat_id is not None else stmt)
        stmt = delete(CmFeedbackCount).where(CmFeedbackCount.learner_id == learner_id, *([CmFeedbackCount.day <= before.date()] if before is not None else []))
        c["feedback_counts"] = n(stmt.where(CmFeedbackCount.chat_id == chat_id) if chat_id is not None else stmt)
        return c

    def erase_learner(self, request_id, now):
        """The records and the request's 'done' mark go in ONE transaction, so a crash leaves either both or neither."""
        r = self.s.get(CmDeletionRequest, request_id, with_for_update=True)
        if r.status == "done":
            out = dict(r.counts or {})
            self.s.commit()
            return out
        counts = self._erase(r.learner_id, r.chat_id, None)
        r.status, r.completed_at, r.counts = "done", now, counts
        self.s.commit()
        return counts

    def erase_data(self, learner_id, chat_id, before):
        c = self._erase(learner_id, chat_id, before)
        self.s.commit()
        return c

    def claim_deletion_notice(self, request_id):
        n = self.s.execute(update(CmDeletionRequest).where(CmDeletionRequest.id == request_id, CmDeletionRequest.notice_status == "").values(notice_status="sending")).rowcount or 0
        self.s.commit()
        return n > 0

    def mark_deletion_notice(self, request_id, status):
        self.s.execute(update(CmDeletionRequest).where(CmDeletionRequest.id == request_id).values(notice_status=status))
        self.s.commit()


def _base():
    from app.cm import channel_store as cs
    return cs.SqlRepo


class SqlReportRepo(SqlReportMixin, _base()):
    """The report repository without the daily class: for the bot (a learner's /report and deletion) and for the pages."""


@contextmanager
def repo_session():
    with sync_session() as s:
        yield SqlReportRepo(s)


# ================================================================ what the worker and the bot call (synchronous: each runs in a thread or in the worker)
def plan_reports() -> dict[str, int]:
    from app.cm import class_store

    with class_store.repo_session() as repo:
        out = flow.plan(repo, store.now_utc())
        out |= {f"retention_{k}": v for k, v in rflow.plan(repo, store.now_utc()).items()}
        return out


def ondemand_sync(learner_id: int) -> str:
    with repo_session() as repo:
        return flow.ondemand(repo, learner_id, store.now_utc())


def request_deletion_sync(learner_id: int) -> str:
    """'created' | 'pending'. The deletion itself runs as a keyed job within a minute."""
    with repo_session() as repo:
        return asyncio.run(rflow.request_deletion(repo, learner_id, store.now_utc(), source="learner", requested_by="learner"))[0]


# ================================================================ dashboard operations
def _need(role: str, capability: str) -> None:
    roles.require(role, capability)


def _group(session, chat_id: int):
    chat = session.get(CmChat, chat_id)
    gs = session.get(CmGroupSettings, chat_id)
    if chat is None or gs is None or chat.type not in group_rules.GROUP_TYPES:
        raise ValidationFailure("That group is not registered.")
    return chat, gs


def _repo(session) -> SqlReportRepo:
    return SqlReportRepo(session)


def _period(kind: str, key: str) -> RR.Period:
    if kind not in RR.PERIODS:
        raise ValidationFailure("Choose week or month.")
    p = RR.parse_key(kind, key)
    if p is None:
        raise ValidationFailure("Use a week as 2026-W46 or a month as 2026-11.")
    return p


def set_report_setting(session, actor: str, role: str, chat_id: int, key: str, raw: Any) -> Any:
    _need(role, "report.manage")
    if key not in REPORT_SETTING_KEYS:
        raise ValidationFailure("That is not a report setting.")
    _group(session, chat_id)
    return store.set_setting(session, actor, role, key, raw, chat_id)


def set_paused(session, actor: str, role: str, chat_id: int, paused: bool) -> None:
    """Pause every automatic step of the group's reports (an admin override). A run waits; Build now still works."""
    _need(role, "report.run")
    _group(session, chat_id)
    store.set_setting(session, actor, role, "report.paused", paused, chat_id, override=True)
    audit(session, actor, "cm.report.pause" if paused else "cm.report.resume", f"chat:{chat_id}", None, {"paused": paused})


def build_now(session, actor: str, role: str, chat_id: int, kind: str, key: str) -> int:
    """Build (and post and send) one period now, whatever the time or the lateness. Creates the run if the planner never made it."""
    _need(role, "report.run")
    chat, _gs = _group(session, chat_id)
    if not layers.valid_timezone(chat.timezone):
        raise ValidationFailure("The group needs a timezone first.")
    p = _period(kind, key)
    today = local_today(store.now_utc(), chat.timezone)
    if p.end >= today:
        raise ValidationFailure("That period has not ended yet. A report is made for a complete week or month.")
    repo = _repo(session)
    now = store.now_utc()
    rid, _new = repo.create_run(chat_id, p, now, "manual", actor, now)
    run = repo.run(rid)
    flow.build_now_job(repo, run, now, actor)
    audit(session, actor, "cm.report.build_now", f"run:{rid}", None, {"kind": kind, "key": p.key})
    return rid


def post_again(session, actor: str, role: str, run_id: int) -> None:
    _need(role, "report.run")
    repo = _repo(session)
    run = repo.run(run_id)
    if run is None or run.status not in ("built", "posted", "late"):
        raise ValidationFailure("Build the report first.")
    cfg = store.effective(session, run.chat_id)
    flow.queue_delivery(repo, run, cfg, store.now_utc(), actor, manual=True, post=True, send=False)
    audit(session, actor, "cm.report.post_again", f"run:{run_id}", None, {})


def send_now(session, actor: str, role: str, run_id: int) -> int:
    _need(role, "report.run")
    repo = _repo(session)
    run = repo.run(run_id)
    if run is None or run.status not in ("built", "posted", "late"):
        raise ValidationFailure("Build the report first.")
    cfg = store.effective(session, run.chat_id)
    out = flow.queue_delivery(repo, run, cfg, store.now_utc(), actor, manual=True, post=False, send=True)
    audit(session, actor, "cm.report.send_now", f"run:{run_id}", None, {"queued": out["send"]})
    return out["send"]


def run_retention_now(session, actor: str, role: str) -> None:
    _need(role, "data.manage")
    rflow.run_now_job(_repo(session), store.now_utc(), actor)
    audit(session, actor, "cm.retention.run_now", "retention", None, {})


def request_deletion_admin(session, actor: str, role: str, learner_id: str, chat_id: str = "") -> int:
    _need(role, "data.manage")
    if not str(learner_id).strip().lstrip("-").isdigit():
        raise ValidationFailure("Enter the learner's numeric Telegram ID.")
    cid = None
    if str(chat_id).strip():
        if not str(chat_id).strip().lstrip("-").isdigit():
            raise ValidationFailure("The group must be a numeric chat ID, or empty for every group.")
        cid = int(chat_id)
        _group(session, cid)
    _status, rid = asyncio.run(rflow.request_deletion(_repo(session), int(learner_id), store.now_utc(), source="admin", requested_by=actor, chat_id=cid))
    return rid


def replay_deletions(session, actor: str, role: str) -> dict:
    _need(role, "data.manage")
    return asyncio.run(rflow.replay_deletions(_repo(session), store.now_utc(), actor))


def set_retention_months(session, actor: str, role: str, chat_id: int | None, raw: Any) -> Any:
    _need(role, "data.manage")
    if chat_id is not None:
        _group(session, chat_id)
    return store.set_setting(session, actor, role, "retention_months", raw, chat_id)


# ================================================================ reading, for the pages and the Overview
def overview(session, now: datetime | None = None) -> list[dict]:
    now = now or store.now_utc()
    out = []
    for chat, gs in session.execute(select(CmChat, CmGroupSettings).join(CmGroupSettings, CmGroupSettings.chat_id == CmChat.chat_id)
                                    .where(CmChat.type.in_(group_rules.GROUP_TYPES), CmChat.status != "removed").order_by(CmChat.chat_id.desc())).all():
        cfg = store.effective(session, chat.chat_id, now)
        runs = list(session.scalars(select(CmReportRun).where(CmReportRun.chat_id == chat.chat_id).order_by(CmReportRun.period_end.desc(), CmReportRun.kind).limit(16)))
        tz_ok = layers.valid_timezone(chat.timezone)
        out.append({"chat": chat, "gs": gs, "cfg": cfg, "runs": runs, "tz_ok": tz_ok, "paused": bool(cfg.get("paused") or cfg.get("report.paused")), "time": RR.clock_of(cfg),
                    "clash": RR.time_clash(RR.clock_of(cfg), cfg),
                    "settings": [{"key": k, "label": SETTING_LABELS[k], "value": cfg.get(k)} for k in REPORT_SETTING_KEYS],
                    "upcoming": [(p.kind, p.key, RR.period_label(p), RR.due_instant(p, chat.timezone, RR.clock_of(cfg))) for p in RR.planned_periods(local_today(now, chat.timezone), cfg)]
                    if tz_ok and RR.clock_of(cfg) else []})
    return out


def detail(session, run_id: int, personal: bool) -> dict | None:
    run = session.get(CmReportRun, run_id)
    if run is None:
        return None
    an = session.scalar(select(CmGroupAnalytics).where(CmGroupAnalytics.chat_id == run.chat_id, CmGroupAnalytics.period == run.kind, CmGroupAnalytics.period_key == run.period_key))
    board = list(session.scalars(select(CmLeaderboard).where(CmLeaderboard.chat_id == run.chat_id, CmLeaderboard.period == run.kind, CmLeaderboard.period_key == run.period_key)
                                 .order_by(CmLeaderboard.rank, CmLeaderboard.learner_id))) if personal else []
    reps = list(session.scalars(select(CmReport).where(CmReport.run_id == run.id).order_by(CmReport.accuracy.desc().nulls_last(), CmReport.id))) if personal else []
    msgs = list(session.scalars(select(CmReportMessage).where(CmReportMessage.run_id == run.id).order_by(CmReportMessage.id)))
    sent = {s: sum(1 for r in reps if r.status == s) for s in RR.REPORT_STATUSES}
    return {"run": run, "chat": session.get(CmChat, run.chat_id), "analytics": an, "data": dict(an.data) if an is not None else None, "board": board, "reports": reps, "messages": msgs,
            "sent": sent, "personal": personal, "label": f"{RR.PERIOD_LABELS[run.kind]} review: {RR.period_label(RR.Period(run.kind, run.period_start, run.period_end, run.period_key))}"}


def data_overview(session, now: datetime | None = None) -> dict:
    now = now or store.now_utc()
    gcfg = store.effective(session, None, now)
    groups = []
    for chat in session.scalars(select(CmChat).where(CmChat.type.in_(group_rules.GROUP_TYPES)).order_by(CmChat.chat_id)):
        cfg = store.effective(session, chat.chat_id, now)
        tz = chat.timezone if layers.valid_timezone(chat.timezone) else "UTC"
        cutoff = RR.retention_cutoff(local_today(now, tz), int(cfg["retention_months"]))
        held = int(session.scalar(select(func.count()).select_from(CmLearnerStat).where(CmLearnerStat.chat_id == chat.chat_id)) or 0)
        groups.append({"chat": chat, "months": int(cfg["retention_months"]), "cutoff": cutoff, "learners": held,
                       "analytics": int(session.scalar(select(func.count()).select_from(CmGroupAnalytics).where(CmGroupAnalytics.chat_id == chat.chat_id)) or 0),
                       "purged": int(session.scalar(select(func.count()).select_from(CmGroupAnalytics).where(CmGroupAnalytics.chat_id == chat.chat_id, CmGroupAnalytics.source_purged_at.is_not(None))) or 0)})
    return {"enabled": bool(gcfg.get("retention.enabled", True)), "global_months": int(gcfg["retention_months"]), "groups": groups,
            "runs": list(session.scalars(select(CmRetentionRun).order_by(CmRetentionRun.id.desc()).limit(10))),
            "deletions": list(session.scalars(select(CmDeletionRequest).order_by(CmDeletionRequest.id.desc()).limit(25))),
            "targets": RR.RETENTION_TARGETS, "deletion_targets": RR.DELETION_TARGETS}


# ---- exports (audited; the personal ones need report.personal)
def _csv(header: list[str], rows: list[list]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    for r in rows:
        w.writerow([RR.csv_safe(c) for c in r])
    return buf.getvalue()


def export_csv(session, actor: str, role: str, what: str, chat_id: int, kind: str = "", key: str = "") -> tuple[str, str]:
    """(file name, CSV text). what: reports | leaderboards | analytics. Reports and leaderboards hold learner IDs and usernames (report.personal); the analytics hold no learner (report.view)."""
    _need(role, "report.personal" if what in ("reports", "leaderboards") else "report.view")
    if what not in ("reports", "leaderboards", "analytics"):
        raise ValidationFailure("Choose reports, leaderboards or analytics.")
    _group(session, chat_id)
    if kind and kind not in RR.PERIODS:
        raise ValidationFailure("Choose week or month.")
    if key:
        _period(kind, key)
    if what == "reports":
        q = select(CmReport).where(CmReport.chat_id == chat_id)
        if kind:
            q = q.where(CmReport.period == kind)
        if key:
            q = q.where(CmReport.period_key == key)
        rows = [{"period": r.period, "period_key": r.period_key, "learner_id": r.learner_id, "username": r.username_snapshot, "answered": r.answered, "correct": r.correct,
                 "accuracy": r.accuracy, "strengths": r.strengths, "weaknesses": r.weaknesses, "record": r.record, "status": r.status}
                for r in session.scalars(q.order_by(CmReport.period_end, CmReport.learner_id))]
        text = _csv(RR.REPORT_HEADER, RR.report_rows(rows))
    elif what == "leaderboards":
        q = select(CmLeaderboard).where(CmLeaderboard.chat_id == chat_id)
        if kind:
            q = q.where(CmLeaderboard.period == kind)
        if key:
            q = q.where(CmLeaderboard.period_key == key)
        rows = [{"period": r.period, "period_key": r.period_key, "rank": r.rank, "learner_id": r.learner_id, "username": r.username_snapshot, "score": r.score, "answered": r.answered,
                 "correct": r.correct, "accuracy": r.accuracy} for r in session.scalars(q.order_by(CmLeaderboard.period_end, CmLeaderboard.rank, CmLeaderboard.learner_id))]
        text = _csv(RR.LEADERBOARD_HEADER, RR.leaderboard_rows(rows))
    else:
        q = select(CmGroupAnalytics).where(CmGroupAnalytics.chat_id == chat_id)
        if kind:
            q = q.where(CmGroupAnalytics.period == kind)
        if key:
            q = q.where(CmGroupAnalytics.period_key == key)
        text = _csv(RR.ANALYTICS_HEADER, RR.analytics_rows([dict(a.data) for a in session.scalars(q.order_by(CmGroupAnalytics.period_end))]))
    audit(session, actor, f"cm.report.export_{what}", f"chat:{chat_id}", None, {"kind": kind, "key": key, "lines": text.count("\n") - 1})
    return f"{what}-{chat_id}{'-' + key if key else ''}.csv", text


def report_counts(session, now: datetime | None = None) -> dict[str, int]:
    """Numbers for the Overview health tiles (merged into store.counts()). Empty when no group is connected."""
    now = now or store.now_utc()

    def n(stmt):
        return session.scalar(stmt) or 0
    groups = n(select(func.count()).select_from(CmGroupSettings).join(CmChat, CmChat.chat_id == CmGroupSettings.chat_id).where(CmChat.status == "active", CmGroupSettings.active.is_(True)))
    last = session.scalar(select(CmRetentionRun).where(CmRetentionRun.status == "done").order_by(CmRetentionRun.finished_at.desc()).limit(1))
    last_any = session.scalar(select(CmRetentionRun).order_by(CmRetentionRun.id.desc()).limit(1))
    unscheduled = 0
    for chat, _gs in session.execute(select(CmChat, CmGroupSettings).join(CmGroupSettings, CmGroupSettings.chat_id == CmChat.chat_id)
                                     .where(CmChat.status == "active", CmGroupSettings.active.is_(True), CmChat.type.in_(group_rules.GROUP_TYPES))).all():
        cfg = store.effective(session, chat.chat_id, now)
        if cfg.get("report.enabled", True) and not cfg.get("schedule.group.report_time"):
            unscheduled += 1
    out = {"retention_enabled": 1 if store.effective(session, None, now).get("retention.enabled", True) else 0,
           "retention_never": 0 if last is not None else 1,
           "retention_stale": 1 if last is not None and last.finished_at and last.finished_at < now - timedelta(hours=48) else 0,
           "retention_failed": 1 if last_any is not None and last_any.status == "failed" else 0,
           "deletions_pending": n(select(func.count()).select_from(CmDeletionRequest).where(CmDeletionRequest.status == "pending", CmDeletionRequest.requested_at < now - timedelta(hours=1))),
           "reports_overdue": n(select(func.count()).select_from(CmReportRun).where(CmReportRun.status == "planned", CmReportRun.due_at < now - timedelta(hours=2))),
           "reports_late": n(select(func.count()).select_from(CmReportRun).where(CmReportRun.status == "late", CmReportRun.updated_at > now - timedelta(days=14))),
           "reports_stuck": n(select(func.count()).select_from(CmReport).where(CmReport.status == "sending", CmReport.updated_at < now - timedelta(minutes=30))),
           "reports_unconfirmed": n(select(func.count()).select_from(CmReport).where(CmReport.status == "unconfirmed", CmReport.updated_at > now - timedelta(days=7))),
           "reports_unscheduled": unscheduled, "reports_total": n(select(func.count()).select_from(CmReportRun))}
    if groups:
        out["reports_groups"] = groups
    return out
