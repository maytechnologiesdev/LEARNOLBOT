"""UserAdminService (sync Session): find learners, summarise one, suspend / reactivate. Every change is audited."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.administration.audit import audit
from app.core.errors import ValidationFailure
from app.database.models import (ActivationLockout, LevelHistory, PaymentRequest, QuizSession, Subscription, SubscriptionEvent, User,
                                 UserProfile, UserProgress, UserWord)
from app.subscriptions import rules

MAX_MATCHES = 5


@dataclass(frozen=True)
class LearnerHit:
    telegram_id: int
    username: str | None
    status: str


@dataclass(frozen=True)
class LearnerCard:
    telegram_id: int
    username: str | None
    status: str
    reachable: bool
    joined_at: datetime
    level: int | None
    level_provisional: bool
    level_changes: int
    words_learned: int
    words_mastered: int
    quizzes_done: int
    streak: int
    longest_streak: int
    last_active: str | None
    pro_until: datetime | None
    open_request: str | None            # e.g. 'ML-2026-000001 (code_issued)'
    locked: bool
    recent_events: tuple[str, ...]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def find(session: Session, query: str) -> list[LearnerHit]:
    """Telegram ID (digits) or a username fragment. At most 5 hits, so the answer always fits one message."""
    q = (query or "").strip().lstrip("@")
    if not q:
        return []
    stmt = select(User.telegram_id, User.username_snapshot, User.status)
    if q.isdigit():
        stmt = stmt.where(User.telegram_id == int(q))
    else:
        like = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(User.username_snapshot.ilike(f"{like}%", escape="\\"))
    return [LearnerHit(*row) for row in session.execute(stmt.order_by(User.telegram_id).limit(MAX_MATCHES))]


def recent(session: Session, limit: int = 8) -> list[LearnerHit]:
    return [LearnerHit(*row) for row in session.execute(
        select(User.telegram_id, User.username_snapshot, User.status).order_by(User.created_at.desc()).limit(limit))]


def card(session: Session, telegram_id: int, now: datetime | None = None) -> LearnerCard | None:
    now = now or _now()
    user = session.scalar(select(User).where(User.telegram_id == telegram_id))
    if user is None:
        return None
    profile = session.scalar(select(UserProfile).where(UserProfile.user_id == user.id))
    progress = session.scalar(select(UserProgress).where(UserProgress.user_id == user.id))
    sub = session.scalar(select(Subscription).where(Subscription.user_id == user.id, Subscription.status == "active",
                                                    Subscription.expires_at > now))
    req = session.scalar(select(PaymentRequest).where(PaymentRequest.user_id == user.id,
                                                      PaymentRequest.status.in_(rules.OPEN_REQUEST_STATUSES)))
    locked = session.scalar(select(ActivationLockout.id).where(
        ActivationLockout.telegram_id == telegram_id, ActivationLockout.status == "open", ActivationLockout.locked_until > now)) is not None
    events = session.scalars(select(SubscriptionEvent).where(SubscriptionEvent.user_id == user.id)
                             .order_by(SubscriptionEvent.created_at.desc()).limit(3))
    return LearnerCard(
        telegram_id=user.telegram_id, username=user.username_snapshot, status=user.status, reachable=user.is_reachable,
        joined_at=user.created_at, level=profile.current_level if profile else None,
        level_provisional=profile.level_provisional if profile else True,
        level_changes=session.scalar(select(func.count()).select_from(LevelHistory).where(LevelHistory.user_id == user.id)) or 0,
        words_learned=session.scalar(select(func.count()).select_from(UserWord).where(UserWord.user_id == user.id)) or 0,
        words_mastered=session.scalar(select(func.count()).select_from(UserWord).where(
            UserWord.user_id == user.id, UserWord.status == "mastered")) or 0,
        quizzes_done=session.scalar(select(func.count()).select_from(QuizSession).where(
            QuizSession.user_id == user.id, QuizSession.status == "done")) or 0,
        streak=progress.streak if progress else 0, longest_streak=progress.longest_streak if progress else 0,
        last_active=progress.last_active_date.isoformat() if progress and progress.last_active_date else None,
        pro_until=sub.expires_at if sub else None,
        open_request=f"{req.reference} ({req.status})" if req else None, locked=locked,
        recent_events=tuple(f"{e.created_at:%Y-%m-%d} {e.event_type}" for e in events))


def _reason(reason: str | None) -> str:
    cleaned = (reason or "").strip()
    if len(cleaned) < 3:
        raise ValidationFailure("Give a short reason. It is kept in the audit log.")
    return cleaned[:300]


def suspend(session: Session, actor: rules.Actor, telegram_id: int, reason: str) -> User:
    rules.require(actor, "users.manage")
    reason = _reason(reason)
    user = session.scalar(select(User).where(User.telegram_id == telegram_id).with_for_update())
    if user is None:
        raise ValidationFailure("No learner with that Telegram ID.")
    if user.status == "suspended":
        raise ValidationFailure("That learner is already suspended.")
    user.status = "suspended"
    audit(session, actor.id, "user.suspend", str(telegram_id), {"status": "active"}, {"status": "suspended", "reason": reason})
    return user


def reactivate(session: Session, actor: rules.Actor, telegram_id: int, reason: str = "reactivated by admin") -> User:
    rules.require(actor, "users.manage")
    reason = _reason(reason)
    user = session.scalar(select(User).where(User.telegram_id == telegram_id).with_for_update())
    if user is None:
        raise ValidationFailure("No learner with that Telegram ID.")
    if user.status != "suspended":
        raise ValidationFailure("That learner is not suspended.")
    user.status = "active"
    audit(session, actor.id, "user.reactivate", str(telegram_id), {"status": "suspended"}, {"status": "active", "reason": reason})
    return user
