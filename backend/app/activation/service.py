"""ActivationService: code issuance, /activate, attempt limiting and lock resets (sync Session).

Activation is ONE short transaction (never split across jobs): validate -> consume the code -> create/extend the
subscription -> events + audit. Any exception propagates, the caller rolls back, and nothing is consumed.
Expected failures (wrong, used, expired, someone else's code) are RETURNED, not raised, so the failed-attempt row
is committed with the rest of the learner's update.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.administration.audit import audit
from app.administration.notifications import AdminNotificationService
from app.core.config import get_settings
from app.core.errors import ValidationFailure
from app.core.logging import get_logger
from app.core.settings_service import SettingsService
from app.database.models import (ActivationAttempt, ActivationCode, ActivationLockout, Payment, PaymentRequest, User)
from app.subscriptions import codes, rules
from app.subscriptions.service import SubscriptionService

log = get_logger("activation")


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class IssuedCode:
    plaintext: str                 # shown to the issuing admin ONCE; never stored or logged
    expires_at: datetime
    reissued: bool


@dataclass(frozen=True)
class ActivationResult:
    outcome: str                   # 'ok' | 'failed' | 'locked'
    expires_at: datetime | None = None
    stacked: bool = False


class ActivationService:
    def __init__(self, session: Session):
        self.session = session
        self.settings = SettingsService(session)

    # ------------------------------------------------------------------ issuing
    def issue(self, actor: rules.Actor, request_id: uuid.UUID, now: datetime | None = None) -> IssuedCode:
        now = now or _now()
        req = self.session.get(PaymentRequest, request_id, with_for_update=True)
        if req is None:
            raise ValidationFailure("Request not found.")
        payment = self.session.scalar(select(Payment).where(Payment.request_id == req.id))
        reissue = rules.check_issuance(request_status=req.status, has_payment=payment is not None,
                                       verifier=payment.verified_by if payment else None, issuer=actor,
                                       enforce_separation=bool(self.settings.get("separation_of_duties")))
        if reissue:
            for old in self.session.scalars(select(ActivationCode).where(ActivationCode.request_id == req.id, ActivationCode.status == "issued")):
                old.status, old.revoked_at, old.revoked_reason = "revoked", now, "reissued"
            self.session.flush()
        pepper = get_settings().activation_code_pepper
        hours = int(self.settings.get("activation_code_expiry_hours"))
        plaintext = codes.generate_code()
        expires = now + timedelta(hours=hours)
        self.session.add(ActivationCode(request_id=req.id, user_id=req.user_id, telegram_id=req.telegram_id,
                                        code_hash=codes.hash_code(pepper, plaintext), status="issued", issued_by=actor.id,
                                        issued_at=now, expires_at=expires))
        req.status = "code_issued"
        self.session.flush()
        audit(self.session, actor.id, "code.reissue" if reissue else "code.issue", req.reference, None,
              {"expires_at": expires.isoformat(), "for_telegram_id": req.telegram_id})    # never the code itself
        return IssuedCode(plaintext, expires, reissue)

    def revoke(self, actor: rules.Actor, code_id: uuid.UUID, reason: str, now: datetime | None = None) -> None:
        rules.require(actor, "codes.issue")
        row = self.session.get(ActivationCode, code_id, with_for_update=True)
        if row is None or row.status != "issued":
            raise ValidationFailure("Only an unused code can be revoked.")
        reason = (reason or "").strip()
        if len(reason) < 3:
            raise ValidationFailure("Give a short reason.")
        row.status, row.revoked_at, row.revoked_reason = "revoked", now or _now(), reason[:300]
        audit(self.session, actor.id, "code.revoke", str(row.request_id), {"status": "issued"}, {"status": "revoked", "reason": reason[:300]})

    # ------------------------------------------------------------------ attempt limiting
    def _state(self, telegram_id: int, now: datetime) -> rules.AttemptState:
        limit = int(self.settings.get("activation_max_failed_attempts"))
        window = int(self.settings.get("activation_attempt_window_minutes"))
        last = self.session.scalar(select(ActivationLockout).where(ActivationLockout.telegram_id == telegram_id)
                                   .order_by(ActivationLockout.locked_at.desc()).limit(1))
        lock_until = last.locked_until if last is not None and last.status == "open" else None
        boundary = None
        if last is not None:
            boundary = max(t for t in (last.locked_at, last.reset_at) if t is not None)
        since = now - timedelta(minutes=window)
        times = list(self.session.scalars(select(ActivationAttempt.attempted_at).where(
            ActivationAttempt.telegram_id == telegram_id, ActivationAttempt.outcome == "failed", ActivationAttempt.attempted_at > since)))
        return rules.attempt_state(times, now, limit=limit, window_minutes=window, lock_until=lock_until, boundary=boundary)

    def _lock(self, user: User, failures: int, now: datetime) -> None:
        for stale in self.session.scalars(select(ActivationLockout).where(ActivationLockout.telegram_id == user.telegram_id,
                                                                          ActivationLockout.status == "open")):
            stale.status = "expired"
        self.session.flush()
        window = int(self.settings.get("activation_attempt_window_minutes"))
        row = ActivationLockout(telegram_id=user.telegram_id, username_snapshot=user.username_snapshot, status="open",
                                failed_count=failures, locked_at=now, locked_until=now + timedelta(minutes=window))
        self.session.add(row)
        self.session.flush()
        who = f"@{user.username_snapshot}" if user.username_snapshot else f"ID {user.telegram_id}"
        AdminNotificationService(self.session).create(
            "code_limit", f"Code limit reached: {who}",
            f"{who} (Telegram ID {user.telegram_id}) entered {failures} wrong activation codes and is locked for {window} minutes. "
            "You can reset the limit so they can try again.", "lockout", str(row.id))
        audit(self.session, "system", "activation.locked", str(user.telegram_id), None, {"failed": failures, "until": row.locked_until.isoformat()})
        log.warning("activation_locked", extra={"telegram_id": user.telegram_id, "failed": failures})

    def _record(self, telegram_id: int, outcome: str, now: datetime) -> None:
        self.session.add(ActivationAttempt(telegram_id=telegram_id, outcome=outcome, attempted_at=now))
        self.session.flush()

    # ------------------------------------------------------------------ /activate
    def activate(self, telegram_id: int, raw_code: str | None, now: datetime | None = None) -> ActivationResult:
        now = now or _now()
        user = self.session.scalar(select(User).where(User.telegram_id == telegram_id).with_for_update())   # serialises this learner
        if user is None:
            raise ValidationFailure("Please send /start first.")
        state = self._state(telegram_id, now)
        if state.locked:                      # do not even look at the code while locked
            self._record(telegram_id, "blocked", now)
            return ActivationResult("locked")
        limit = int(self.settings.get("activation_max_failed_attempts"))

        normalized = codes.normalize_code(raw_code)
        row = None
        if normalized is not None:
            row = self.session.scalar(select(ActivationCode).where(
                ActivationCode.code_hash == codes.hash_code(get_settings().activation_code_pepper, normalized)).with_for_update())
        snapshot = rules.CodeSnapshot(row.status, row.telegram_id, row.expires_at) if row is not None else None
        if not rules.code_usable(snapshot, telegram_id, now):
            self._record(telegram_id, "failed", now)
            if state.failures + 1 >= limit:
                self._lock(user, state.failures + 1, now)
                return ActivationResult("locked")
            return ActivationResult("failed")

        # ---- success: still inside the same transaction
        row.status, row.used_at = "used", now
        req = self.session.get(PaymentRequest, row.request_id, with_for_update=True)
        sub, stacked = SubscriptionService(self.session).apply_months(
            user.id, req.months, source="code", actor=f"user:{telegram_id}", detail={"request": req.reference}, now=now)
        req.status = "activated"
        self._record(telegram_id, "success", now)
        audit(self.session, f"user:{telegram_id}", "subscription.activate", req.reference, None,
              {"expires_at": sub.expires_at.isoformat(), "stacked": stacked})
        return ActivationResult("ok", sub.expires_at, stacked)

    # ------------------------------------------------------------------ admin: help a locked learner
    def reset_lockout(self, actor: rules.Actor, lockout_id: uuid.UUID, note: str = "", now: datetime | None = None) -> ActivationLockout:
        rules.require(actor, "codes.issue")
        row = self.session.get(ActivationLockout, lockout_id, with_for_update=True)
        if row is None:
            raise ValidationFailure("Lock not found.")
        if row.status != "open":
            raise ValidationFailure("This lock has already been reset or has ended.")
        row.status, row.reset_by, row.reset_at, row.note = "reset", actor.id, now or _now(), (note or "").strip()[:300] or None
        audit(self.session, actor.id, "activation.reset_lock", str(row.telegram_id), {"status": "open"}, {"status": "reset"})
        AdminNotificationService(self.session).mark_read_for("lockout", str(row.id))
        return row
