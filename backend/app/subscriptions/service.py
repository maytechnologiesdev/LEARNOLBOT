"""SubscriptionService (sync Session; bots call it through session.run_sync). Owns plans, subscriptions and expiry."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.administration.audit import audit
from app.core.errors import ValidationFailure
from app.database.models import PlanEntitlement, Subscription, SubscriptionEvent, SubscriptionPlan, User
from app.subscriptions import money, months, rules

PRO_PLAN = "pro"
FREE_PLAN = "free"
PRO_ENTITLEMENTS = {"content_cap_level": 5, "tutoring": True}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def seed_billing(session: Session) -> None:
    """Idempotent. Creates the Free and Pro plans if missing; NEVER overwrites a price the admin has changed."""
    plans = {p.code: p for p in session.scalars(select(SubscriptionPlan))}
    if FREE_PLAN not in plans:
        session.add(SubscriptionPlan(code=FREE_PLAN, name="Free", price_kobo=0, duration_months=0))
    if PRO_PLAN not in plans:
        plans[PRO_PLAN] = SubscriptionPlan(code=PRO_PLAN, name="Pro", price_kobo=50_000, duration_months=3)   # N500 for 3 months
        session.add(plans[PRO_PLAN])
    session.flush()
    pro = plans[PRO_PLAN]
    have = set(session.scalars(select(PlanEntitlement.key).where(PlanEntitlement.plan_id == pro.id)))
    for key, value in PRO_ENTITLEMENTS.items():
        if key not in have:
            session.add(PlanEntitlement(plan_id=pro.id, key=key, value={"v": value}))
    session.flush()


class SubscriptionService:
    def __init__(self, session: Session):
        self.session = session

    # ---- plan
    def pro_plan(self) -> SubscriptionPlan:
        plan = self.session.scalar(select(SubscriptionPlan).where(SubscriptionPlan.code == PRO_PLAN))
        if plan is None:
            seed_billing(self.session)
            plan = self.session.scalar(select(SubscriptionPlan).where(SubscriptionPlan.code == PRO_PLAN))
        return plan

    def set_price(self, actor: rules.Actor, price_naira: str) -> SubscriptionPlan:
        """Dashboard price change. Applies to NEW requests only; existing requests keep the price they were made at."""
        rules.require(actor, "settings.write")
        kobo = money.validate_price_kobo(money.naira_to_kobo(price_naira))
        plan = self.pro_plan()
        before = {"price_kobo": plan.price_kobo}
        plan.price_kobo = kobo
        audit(self.session, actor.id, "plan.price_change", PRO_PLAN, before, {"price_kobo": kobo})
        return plan

    # ---- reads
    def active_for(self, user_id: uuid.UUID, now: datetime | None = None, lock: bool = False) -> Subscription | None:
        now = now or _now()
        q = select(Subscription).where(Subscription.user_id == user_id, Subscription.status == "active", Subscription.expires_at > now)
        return self.session.scalar(q.with_for_update() if lock else q)

    def is_pro(self, telegram_id: int, now: datetime | None = None) -> bool:
        uid = self.session.scalar(select(User.id).where(User.telegram_id == telegram_id))
        return uid is not None and self.active_for(uid, now) is not None

    # ---- create / extend (used by activation and by manual grants; the caller owns the transaction)
    def apply_months(self, user_id: uuid.UUID, n_months: int, *, source: str, actor: str, detail: dict, now: datetime | None = None) -> tuple[Subscription, bool]:
        """Create or extend. Returns (subscription, stacked). Locks the learner's active row so concurrent grants serialise."""
        now = now or _now()
        # A previous subscription that ran out but was never swept must not block the new one (unique 'active' index).
        for stale in self.session.scalars(select(Subscription).where(
                Subscription.user_id == user_id, Subscription.status == "active", Subscription.expires_at <= now).with_for_update()):
            stale.status = "expired"
        self.session.flush()
        current = self.active_for(user_id, now, lock=True)
        period = months.compute_period(now, n_months,
                                       current_expires_at=current.expires_at if current else None,
                                       current_starts_at=current.starts_at if current else None,
                                       current_anchor_day=current.anchor_day if current else None)
        if current is not None:
            current.expires_at = period.expires_at
            sub = current
        else:
            sub = Subscription(user_id=user_id, plan_id=self.pro_plan().id, status="active", starts_at=period.starts_at,
                               expires_at=period.expires_at, anchor_day=period.anchor_day, source=source)
            self.session.add(sub)
            self.session.flush()
        self.session.add(SubscriptionEvent(subscription_id=sub.id, user_id=user_id, event_type="extended" if period.stacked else "activated",
                                           detail={**detail, "months": n_months, "expires_at": period.expires_at.isoformat()}, actor=actor))
        self.session.flush()
        return sub, period.stacked

    def manual_grant(self, actor: rules.Actor, telegram_id: int, n_months: int, reason: str) -> Subscription:
        """Super Admin grant or extension. A reason is mandatory and the action is audited."""
        if not actor.is_super:
            raise ValidationFailure("Only the Super Admin can grant Pro.")
        reason = (reason or "").strip()
        if len(reason) < 5:
            raise ValidationFailure("Give a reason (at least a few words). It is kept in the audit log.")
        if not 1 <= n_months <= 24:
            raise ValidationFailure("Months must be between 1 and 24.")
        user = self.session.scalar(select(User).where(User.telegram_id == telegram_id))
        if user is None:
            raise ValidationFailure("No learner with that Telegram ID.")
        sub, stacked = self.apply_months(user.id, n_months, source="manual", actor=actor.id, detail={"reason": reason[:300]})
        audit(self.session, actor.id, "subscription.grant", str(telegram_id), None,
              {"months": n_months, "expires_at": sub.expires_at.isoformat(), "stacked": stacked, "reason": reason[:300]})
        return sub

    # ---- expiry
    def expire_due(self, now: datetime | None = None) -> list[tuple[int, uuid.UUID]]:
        """Mark ended subscriptions expired (idempotent). Returns [(telegram_id, subscription_id)] newly expired.
        Only Pro entitlements end; the subscription and its events stay as history."""
        now = now or _now()
        out = []
        rows = self.session.execute(select(Subscription, User.telegram_id).join(User, User.id == Subscription.user_id)
                                    .where(Subscription.status == "active", Subscription.expires_at <= now).with_for_update(skip_locked=True)).all()
        for sub, tg in rows:
            sub.status = "expired"
            self.session.add(SubscriptionEvent(subscription_id=sub.id, user_id=sub.user_id, event_type="expired", actor="system",
                                               dedupe_key=f"expired:{sub.id}:{sub.expires_at:%Y%m%d%H%M}", detail={}))
            out.append((tg, sub.id))
        self.session.flush()
        return out
