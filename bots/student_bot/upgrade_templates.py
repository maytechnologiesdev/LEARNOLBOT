"""Learner-facing N5 messages. Deliberately short: a learner is told only what they need to act.
No internals (hashes, expiry rules, who sees what, why a code failed). Pure functions; every dynamic value escaped."""
from __future__ import annotations

from datetime import datetime

from app.core.messaging import escape_html as esc
from app.subscriptions.money import format_naira
from app.subscriptions.months import format_expiry

ACTIVATE_USAGE = "Send /activate followed by your code, for example <code>/activate OLABCD2345</code>"
ACTIVATE_FAILED = "That code didn't work. Please check it and try again."
RESET_DONE = "You can try /activate again."


def upgrade_text(reference: str, amount_kobo: int, months: int, instructions: str, contact_url: str, pro_until: datetime | None) -> str:
    lines = [f"<b>Go Pro</b>: {format_naira(amount_kobo)} for {months} months"]
    if pro_until is not None:
        lines.append(f"You are on Pro until {esc(format_expiry(pro_until))}. This adds {months} more months.")
    lines.append(f"\nYour reference: <code>{esc(reference)}</code>")
    if instructions.strip():
        lines.append(f"\n{esc(instructions.strip())}")
    lines.append(f"\nAfter paying, send your reference and payment details to <a href=\"{esc(contact_url)}\">the payment administrator</a>. "
                 "You will get an activation code.")
    lines.append("\nThen send: /activate YOURCODE")
    return "\n".join(lines)


def activated(expires_at: datetime) -> str:
    return f"✅ Pro is active until <b>{esc(format_expiry(expires_at))}</b> (Lagos time)."


def locked(contact_url: str) -> str:
    return f"Too many attempts. Please try again later or contact <a href=\"{esc(contact_url)}\">support</a>."


def granted(expires_at: datetime) -> str:
    return f"Pro is active until <b>{esc(format_expiry(expires_at))}</b> (Lagos time)."


def expiry_notice(days: int, expires_at: datetime) -> str:
    when = "today" if days <= 0 else "tomorrow" if days == 1 else f"in {days} days"
    return f"Your Pro plan ends {when} ({esc(format_expiry(expires_at))}). Send /upgrade to renew."


def expired() -> str:
    return "Your Pro plan has ended. Send /upgrade to renew."
