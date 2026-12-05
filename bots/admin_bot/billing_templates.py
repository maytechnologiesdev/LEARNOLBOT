"""Admin bot N5 messages (HTML). Every dynamic value is escaped. No codes, no secrets."""
from __future__ import annotations

from app.core.messaging import escape_html as esc
from app.subscriptions.money import format_naira
from app.subscriptions.months import format_expiry


_ICONS = {"payment_request": "💳", "code_limit": "🔒", "incident_alert": "🚨", "broadcast_done": "📣", "cm_alert": "⚠️"}
_PAGES = {"code_limit": "locked", "payment_request": "payments", "cm_alert": "cm/alerts"}       # kinds that have a page on the admin website


def notification_text(kind: str, title: str, body: str, base_url: str) -> str:
    lines = [f"{_ICONS.get(kind, '🔔')} <b>{esc(title)}</b>", esc(body)]
    if base_url and kind in _PAGES:
        lines.append(f"{esc(base_url.rstrip('/'))}/admin/{_PAGES[kind]}")
    return "\n".join(lines)


def _who(username, telegram_id) -> str:
    return f"@{esc(username)} ({telegram_id})" if username else f"ID {telegram_id}"


def pending_list(rows) -> str:
    if not rows:
        return "No open payment requests."
    out = ["<b>Open payment requests</b> (verify and issue codes on the website)"]
    names = {"pending": "awaiting check", "verified": "verified, no code yet", "code_issued": "code issued"}
    for req, _pay in rows[:20]:
        out.append(f"{esc(req.reference)}  {format_naira(req.amount_kobo)}  {names[req.status]}\n   {_who(req.username_snapshot, req.telegram_id)}")
    return "\n".join(out)


def subscriptions_list(rows) -> str:
    if not rows:
        return "No active Pro learners."
    out = [f"<b>Active Pro</b> ({len(rows)})"]
    for sub, tg, name in rows[:25]:
        out.append(f"{_who(name, tg)}  until {esc(format_expiry(sub.expires_at))}")
    return "\n".join(out)


def codes_list(rows) -> str:
    if not rows:
        return "No codes issued yet."
    out = ["<b>Recent codes</b> (never shown: stored as hashes)"]
    for c, ref in rows[:20]:
        out.append(f"{esc(ref)}  {c.status}  learner {c.telegram_id}  expires {esc(format_expiry(c.expires_at))}")
    return "\n".join(out)


def locked_list(active) -> str:
    if not active:
        return "No learner is locked right now."
    out = ["<b>Locked by code limit</b>"]
    for lock in active[:20]:
        out.append(f"{_who(lock.username_snapshot, lock.telegram_id)}  {lock.failed_count} wrong codes  unlocks {esc(format_expiry(lock.locked_until))}")
    return "\n".join(out)


RESET_OK = "Limit reset. The learner can try again."
RESET_GONE = "That lock has already been reset or has ended."
