"""Read queries for the admin website (sync Session). No writes here."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.administration.notifications import AdminNotificationService
from app.database.models import (ActivationCode, ActivationLockout, AdminAuditLog, Payment, PaymentRequest, Subscription, SubscriptionPlan, User)
from app.subscriptions.months import LAGOS


def _count(session: Session, stmt) -> int:
    return session.scalar(select(func.count()).select_from(stmt.subquery())) or 0


def summary(session: Session) -> dict:
    now = datetime.now(timezone.utc)
    month_start = datetime.now(LAGOS).replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    revenue = session.scalar(select(func.coalesce(func.sum(Payment.amount_kobo), 0)).where(Payment.verified_at >= month_start)) or 0
    return {
        "awaiting_verification": _count(session, select(PaymentRequest.id).where(PaymentRequest.status == "pending")),
        "awaiting_code": _count(session, select(PaymentRequest.id).where(PaymentRequest.status == "verified")),
        "code_out": _count(session, select(PaymentRequest.id).where(PaymentRequest.status == "code_issued")),
        "active_pro": _count(session, select(Subscription.id).where(Subscription.status == "active", Subscription.expires_at > now)),
        "locked": _count(session, select(ActivationLockout.id).where(ActivationLockout.status == "open", ActivationLockout.locked_until > now)),
        "learners": _count(session, select(User.id)),
        "revenue_month_kobo": int(revenue),
        "unread": AdminNotificationService(session).unread_count(),
    }


def open_requests(session: Session, limit: int = 100):
    """Open requests with their payment (if verified), oldest first so nothing is forgotten."""
    q = (select(PaymentRequest, Payment).outerjoin(Payment, Payment.request_id == PaymentRequest.id)
         .where(PaymentRequest.status.in_(("pending", "verified", "code_issued"))).order_by(PaymentRequest.created_at).limit(limit))
    return session.execute(q).all()


def recent_requests(session: Session, limit: int = 30):
    q = (select(PaymentRequest, Payment).outerjoin(Payment, Payment.request_id == PaymentRequest.id)
         .where(PaymentRequest.status.in_(("activated", "cancelled"))).order_by(PaymentRequest.updated_at.desc()).limit(limit))
    return session.execute(q).all()


def codes_list(session: Session, limit: int = 100):
    """Hash-free view: reference, learner, status and times. The code itself cannot be shown; it is not stored."""
    q = (select(ActivationCode, PaymentRequest.reference).join(PaymentRequest, PaymentRequest.id == ActivationCode.request_id)
         .order_by(ActivationCode.issued_at.desc()).limit(limit))
    return session.execute(q).all()


def subscriptions_list(session: Session, search: str = "", limit: int = 100):
    q = (select(Subscription, User.telegram_id, User.username_snapshot).join(User, User.id == Subscription.user_id)
         .where(Subscription.status == "active", Subscription.expires_at > datetime.now(timezone.utc)).order_by(Subscription.expires_at))
    search = search.strip().lstrip("@")
    if search:
        q = q.where(User.telegram_id == int(search)) if search.isdigit() else q.where(User.username_snapshot.ilike(f"%{search}%"))
    return session.execute(q.limit(limit)).all()


def lockouts(session: Session, limit: int = 50):
    now = datetime.now(timezone.utc)
    rows = session.scalars(select(ActivationLockout).order_by(ActivationLockout.locked_at.desc()).limit(limit)).all()
    active = [r for r in rows if r.status == "open" and r.locked_until > now]
    return active, [r for r in rows if r not in active]


def audit_rows(session: Session, limit: int = 100):
    return session.scalars(select(AdminAuditLog).order_by(AdminAuditLog.occurred_at.desc()).limit(limit)).all()


def pro_plan(session: Session) -> SubscriptionPlan | None:
    return session.scalar(select(SubscriptionPlan).where(SubscriptionPlan.code == "pro"))
