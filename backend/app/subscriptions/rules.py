"""Pure business rules for N5. No database, no framework: everything here is unit-tested with the stdlib.

The services call these functions with plain data, so the rules are tested without a database.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from app.core.errors import ValidationFailure
from app.subscriptions.months import days_until

OPEN_REQUEST_STATUSES = ("pending", "verified", "code_issued")
REQUEST_STATUSES = OPEN_REQUEST_STATUSES + ("activated", "cancelled")
CODE_STATUSES = ("issued", "used", "revoked")

REFERENCE_RE = re.compile(r"^ML-\d{4}-\d{6}$")
_BANK_REF_OK = re.compile(r"^[A-Z0-9][A-Z0-9\-_/.]{5,63}$")


# ------------------------------------------------------------------ people and permissions
@dataclass(frozen=True)
class Actor:
    """Who is acting: a web admin ('web:MAYTECHNOLOGIES') or a Telegram admin ('admin:123')."""
    id: str
    permissions: frozenset[str] = field(default_factory=frozenset)
    is_super: bool = False

    def can(self, permission: str) -> bool:
        return self.is_super or permission in self.permissions


def require(actor: Actor, permission: str) -> None:
    if not actor.can(permission):
        raise ValidationFailure("You do not have permission to do that.")


# ------------------------------------------------------------------ references
def format_reference(year: int, sequence_value: int) -> str:
    """ML-YYYY-NNNNNN from a database sequence value."""
    if sequence_value < 1 or sequence_value > 999_999:
        raise ValueError("payment reference sequence out of range")
    return f"ML-{year:04d}-{sequence_value:06d}"


def normalize_bank_reference(raw: str | None) -> str:
    """Upper-case, single token. The unique constraint is on this normalised value."""
    cleaned = re.sub(r"\s+", "", (raw or "")).upper()
    if not _BANK_REF_OK.match(cleaned):
        raise ValidationFailure("Enter the bank reference exactly as it appears on the bank record (6-64 letters or digits).")
    return cleaned


# ------------------------------------------------------------------ verification and issuance
def check_verification(*, request_status: str, expected_kobo: int, amount_kobo: int, paid_on: date, today: date,
                       bank_reference: str) -> str:
    """Validate a payment record. Returns the normalised bank reference or raises ValidationFailure."""
    if request_status != "pending":
        raise ValidationFailure("This request is not waiting for verification.")
    ref = normalize_bank_reference(bank_reference)
    if amount_kobo <= 0:
        raise ValidationFailure("Enter the amount received.")
    if amount_kobo < expected_kobo:
        raise ValidationFailure("The amount received is lower than the price of this request.")
    if paid_on > today:
        raise ValidationFailure("The payment date cannot be in the future.")
    if (today - paid_on).days > 366:
        raise ValidationFailure("The payment date is more than a year old. Check it.")
    return ref


def separation_violation(*, verifier: str | None, issuer: Actor, enforce: bool) -> bool:
    """The person who verified a payment may not issue its code, unless the issuer is the Super Admin."""
    return bool(enforce and not issuer.is_super and verifier is not None and verifier == issuer.id)


def check_issuance(*, request_status: str, has_payment: bool, verifier: str | None, issuer: Actor, enforce_separation: bool) -> bool:
    """Validate code issuance. Returns True when this is a REISSUE (an earlier code must be revoked)."""
    require(issuer, "codes.issue")
    if not has_payment or request_status not in ("verified", "code_issued"):
        raise ValidationFailure("A code can only be issued after the payment has been verified.")
    if separation_violation(verifier=verifier, issuer=issuer, enforce=enforce_separation):
        raise ValidationFailure("The person who verified the payment cannot issue its code. Ask another administrator.")
    return request_status == "code_issued"


# ------------------------------------------------------------------ activation
@dataclass(frozen=True)
class CodeSnapshot:
    status: str
    telegram_id: int
    expires_at: datetime


def code_usable(code: CodeSnapshot | None, telegram_id: int, now: datetime) -> bool:
    """One-time, bound to the learner's Telegram ID, unexpired. Anything else looks the same to the learner."""
    return bool(code and code.status == "issued" and code.telegram_id == telegram_id and code.expires_at > now)


# ------------------------------------------------------------------ attempt limiting
@dataclass(frozen=True)
class AttemptState:
    locked: bool
    failures: int


def count_failures(failure_times: list[datetime], now: datetime, window_minutes: int,
                   boundary: datetime | None = None) -> int:
    """Failed attempts inside the rolling window, ignoring anything at or before `boundary`
    (the last lock or admin reset: those failures were already dealt with)."""
    start = now - timedelta(minutes=window_minutes)
    if boundary is not None and boundary > start:
        start = boundary
    return sum(1 for t in failure_times if t > start)


def attempt_state(failure_times: list[datetime], now: datetime, *, limit: int, window_minutes: int,
                  lock_until: datetime | None, boundary: datetime | None) -> AttemptState:
    """Locked while an unreset lock is still running; otherwise locked once failures reach the limit."""
    if lock_until is not None and lock_until > now:
        return AttemptState(True, limit)
    failures = count_failures(failure_times, now, window_minutes, boundary)
    return AttemptState(failures >= limit, failures)


# ------------------------------------------------------------------ expiry notices
def notice_due(expires_at: datetime, now: datetime, notice_days: tuple[int, ...] = (7, 3, 1)) -> int | None:
    """Which reminder (7, 3 or 1 days) is due today, or None. Counted in Lagos calendar days."""
    remaining = days_until(expires_at, now)
    return remaining if remaining in notice_days else None
