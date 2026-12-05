"""PaymentService: upgrade requests and manual verification (sync Session)."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.administration.audit import audit
from app.administration.notifications import AdminNotificationService
from app.core.errors import ValidationFailure
from app.database.models import Payment, PaymentRequest, User
from app.subscriptions import money, months, rules
from app.subscriptions.service import SubscriptionService


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class UpgradeView:
    """Everything /upgrade needs to show, as plain data (no ORM objects reach the bot)."""
    reference: str
    amount_kobo: int
    months: int
    instructions: str
    pro_until: datetime | None


class PaymentService:
    def __init__(self, session: Session):
        self.session = session

    def open_request_for(self, user_id: uuid.UUID) -> PaymentRequest | None:
        return self.session.scalar(select(PaymentRequest).where(PaymentRequest.user_id == user_id,
                                                                PaymentRequest.status.in_(rules.OPEN_REQUEST_STATUSES)))

    def create_request(self, telegram_id: int) -> tuple[PaymentRequest, bool]:
        """/upgrade. Idempotent: an open request is returned again instead of creating another. Returns (request, created)."""
        user = self.session.scalar(select(User).where(User.telegram_id == telegram_id).with_for_update())
        if user is None:
            raise ValidationFailure("Please send /start first.")
        existing = self.open_request_for(user.id)
        if existing is not None:
            return existing, False
        plan = SubscriptionService(self.session).pro_plan()
        seq = self.session.scalar(text("SELECT nextval('payment_reference_seq')"))
        year = months.to_lagos(_now()).year
        req = PaymentRequest(reference=rules.format_reference(year, int(seq)), user_id=user.id, telegram_id=telegram_id,
                             username_snapshot=user.username_snapshot, plan_id=plan.id, amount_kobo=plan.price_kobo,
                             months=plan.duration_months, status="pending")
        self.session.add(req)
        self.session.flush()
        who = f"@{user.username_snapshot}" if user.username_snapshot else f"ID {telegram_id}"
        AdminNotificationService(self.session).create(
            "payment_request", f"New upgrade request {req.reference}",
            f"{who} wants Pro for {money.format_naira(req.amount_kobo)}. Reference {req.reference}. Telegram ID {telegram_id}.",
            "payment_request", str(req.id))
        audit(self.session, "system", "payment.request_created", req.reference, None, {"amount_kobo": req.amount_kobo, "telegram_id": telegram_id})
        return req, True

    def upgrade_view(self, telegram_id: int) -> UpgradeView:
        req, _ = self.create_request(telegram_id)
        subs = SubscriptionService(self.session)
        active = subs.active_for(req.user_id)
        from app.core.settings_service import SettingsService
        return UpgradeView(req.reference, req.amount_kobo, req.months, str(SettingsService(self.session).get("payment_instructions") or ""),
                           active.expires_at if active else None)

    # ---- admin side
    def verify(self, actor: rules.Actor, request_id: uuid.UUID, *, bank_reference: str, amount_kobo: int, paid_on: date) -> Payment:
        """Record the bank evidence. One bank reference can verify only one request (unique constraint)."""
        rules.require(actor, "payments.verify")
        req = self.session.get(PaymentRequest, request_id, with_for_update=True)
        if req is None:
            raise ValidationFailure("Request not found.")
        today = months.to_lagos(_now()).date()
        ref = rules.check_verification(request_status=req.status, expected_kobo=req.amount_kobo, amount_kobo=amount_kobo,
                                       paid_on=paid_on, today=today, bank_reference=bank_reference)
        if self.session.scalar(select(Payment.id).where(Payment.bank_reference == ref)) is not None:
            raise ValidationFailure("That bank reference has already been used for another request.")
        payment = Payment(request_id=req.id, bank_reference=ref, amount_kobo=amount_kobo, paid_on=paid_on,
                          verified_by=actor.id, verified_at=_now())
        try:
            with self.session.begin_nested():
                self.session.add(payment)
                self.session.flush()
        except IntegrityError:
            raise ValidationFailure("That bank reference has already been used for another request.") from None
        req.status = "verified"
        audit(self.session, actor.id, "payment.verify", req.reference, {"status": "pending"},
              {"status": "verified", "bank_reference": ref, "amount_kobo": amount_kobo, "paid_on": paid_on.isoformat()})
        AdminNotificationService(self.session).mark_read_for("payment_request", str(req.id))
        return payment

    def cancel(self, actor: rules.Actor, request_id: uuid.UUID, reason: str) -> PaymentRequest:
        rules.require(actor, "payments.verify")
        req = self.session.get(PaymentRequest, request_id, with_for_update=True)
        if req is None or req.status != "pending":
            raise ValidationFailure("Only a request that has not been verified can be cancelled.")
        reason = (reason or "").strip()
        if len(reason) < 3:
            raise ValidationFailure("Give a short reason.")
        req.status, req.cancelled_reason = "cancelled", reason[:300]
        audit(self.session, actor.id, "payment.cancel", req.reference, {"status": "pending"}, {"status": "cancelled", "reason": reason[:300]})
        AdminNotificationService(self.session).mark_read_for("payment_request", str(req.id))
        return req
