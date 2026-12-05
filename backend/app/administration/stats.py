"""StatsService (sync Session): the numbers behind /stats. Read-only."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database.models import (Incident, Payment, PaymentRequest, QuizAttempt, QuizSession, Subscription, User, UserProgress,
                                 UserWord, Word)
from app.subscriptions.months import LAGOS


@dataclass(frozen=True)
class Stats:
    learners: int = 0
    new_7d: int = 0
    active_today: int = 0
    active_7d: int = 0
    suspended: int = 0
    unreachable: int = 0
    pro: int = 0
    free: int = 0
    revenue_month_kobo: int = 0
    revenue_total_kobo: int = 0
    payments_awaiting_check: int = 0
    payments_awaiting_code: int = 0
    words_pending_approval: int = 0
    words_published: int = 0
    words_delivered_today: int = 0
    words_delivered_total: int = 0
    quizzes_today: int = 0
    quizzes_7d: int = 0
    answers_7d: int = 0
    correct_7d: int = 0
    open_incidents: int = 0
    critical_incidents: int = 0

    @property
    def accuracy_7d(self) -> float | None:
        return None if self.answers_7d == 0 else self.correct_7d / self.answers_7d


def _count(session: Session, stmt) -> int:
    return int(session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)


def lagos_day_start(now: datetime) -> datetime:
    return now.astimezone(LAGOS).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def collect(session: Session, now: datetime | None = None) -> Stats:
    now = now or datetime.now(timezone.utc)
    today_start = lagos_day_start(now)
    week_start = today_start - timedelta(days=6)                       # today plus the six days before it
    month_start = now.astimezone(LAGOS).replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    today = now.astimezone(LAGOS).date()
    learners = _count(session, select(User.id))
    pro = int(session.scalar(select(func.count(func.distinct(Subscription.user_id))).where(
        Subscription.status == "active", Subscription.expires_at > now)) or 0)
    def revenue(since):
        return int(session.scalar(select(func.coalesce(func.sum(Payment.amount_kobo), 0)).where(Payment.verified_at >= since)) or 0)

    return Stats(
        learners=learners,
        new_7d=_count(session, select(User.id).where(User.created_at >= week_start)),
        active_today=_count(session, select(UserProgress.id).where(UserProgress.last_active_date == today)),
        active_7d=_count(session, select(UserProgress.id).where(UserProgress.last_active_date >= today - timedelta(days=6))),
        suspended=_count(session, select(User.id).where(User.status == "suspended")),
        unreachable=_count(session, select(User.id).where(User.is_reachable.is_(False))),
        pro=pro, free=max(learners - pro, 0),
        revenue_month_kobo=revenue(month_start), revenue_total_kobo=revenue(datetime(2000, 1, 1, tzinfo=timezone.utc)),
        payments_awaiting_check=_count(session, select(PaymentRequest.id).where(PaymentRequest.status == "pending")),
        payments_awaiting_code=_count(session, select(PaymentRequest.id).where(PaymentRequest.status == "verified")),
        words_pending_approval=_count(session, select(Word.id).where(Word.status == "pending_approval")),
        words_published=_count(session, select(Word.id).where(Word.status == "published")),
        words_delivered_today=_count(session, select(UserWord.id).where(UserWord.first_seen_at >= today_start)),
        words_delivered_total=_count(session, select(UserWord.id)),
        quizzes_today=_count(session, select(QuizSession.id).where(QuizSession.started_at >= today_start)),
        quizzes_7d=_count(session, select(QuizSession.id).where(QuizSession.started_at >= week_start)),
        answers_7d=_count(session, select(QuizAttempt.id).where(QuizAttempt.answered_at >= week_start)),
        correct_7d=_count(session, select(QuizAttempt.id).where(QuizAttempt.answered_at >= week_start, QuizAttempt.is_correct.is_(True))),
        open_incidents=_count(session, select(Incident.id).where(Incident.status != "resolved")),
        critical_incidents=_count(session, select(Incident.id).where(Incident.status != "resolved", Incident.severity == "critical")),
    )
