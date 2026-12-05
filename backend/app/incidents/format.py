"""Formatting of audited errors for humans (admin bot now, dashboard later). Pure, stdlib only.

Times are shown in the admin's timezone AND UTC so there is never any doubt. Only redacted data goes in.
"""
from __future__ import annotations

import html
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

ADMIN_TZ = "Africa/Lagos"


@dataclass(frozen=True)
class ErrorRow:
    event_id: str
    incident_id: str
    occurred_at: datetime
    severity: str
    service: str
    issue: str                 # incident title (redacted)
    exception_type: str
    activity: str              # what the user was doing
    telegram_id: int | None
    user_message: str          # the friendly text the user saw
    correlation_id: str | None
    occurrences: int = 1
    status: str = "open"
    update_kind: str = ""
    traceback: str = ""        # only filled by the detail query


def fmt_time(dt: datetime, tz: str = ADMIN_TZ) -> str:
    local = dt.astimezone(ZoneInfo(tz))
    return f"{local:%d %b %Y %H:%M:%S} {local.tzname()} ({dt.astimezone(ZoneInfo('UTC')):%H:%M} UTC)"


def _e(x) -> str:
    return html.escape(str(x if x is not None else "-"), quote=False)


def list_line(r: ErrorRow) -> str:
    who = f"user {r.telegram_id}" if r.telegram_id else "no user"
    return (f"<b>{_e(r.severity).upper()}</b> · {_e(fmt_time(r.occurred_at))}\n"
            f"{_e(r.issue[:120])}\n↳ {who}: {_e(r.activity or 'unknown activity')}\n"
            f"<code>{_e(r.event_id[:8])}</code> · {_e(r.service)} · ×{r.occurrences}")


def detail_text(r: ErrorRow, max_tb: int = 1500, show_traceback: bool = True) -> str:
    """`show_traceback=False` is what the admin bot uses by default (N6); the pure formatter keeps the old behaviour."""
    tb = r.traceback[-max_tb:] if (r.traceback and show_traceback) else ""
    lines = [f"<b>Error {_e(r.event_id[:8])}</b> ({_e(r.severity)}, {_e(r.status)})",
             f"When: {_e(fmt_time(r.occurred_at))}", f"Issue: {_e(r.issue)}", f"Type: {_e(r.exception_type)}",
             f"Service: {_e(r.service)} · seen {r.occurrences}×",
             f"User: {_e(r.telegram_id)}", f"Was doing: {_e(r.activity or 'unknown')} ({_e(r.update_kind or '-')})",
             f"Shown to user: {_e(r.user_message or '-')}", f"Correlation ID: <code>{_e(r.correlation_id)}</code>"]
    if tb:
        lines.append(f"\n<pre>{_e(tb)}</pre>")
    return "\n".join(lines)


def summary_text(total_today: int, users_today: int, open_incidents: int, top: list[tuple[str, int]]) -> str:
    lines = [f"<b>Errors today</b>: {total_today} ({users_today} users affected)", f"Open incidents: {open_incidents}"]
    lines += [f"• {_e(title[:80])} ×{n}" for title, n in top]
    return "\n".join(lines)


# ---------------------------------------------------------------- N6: /incidents (incident-level view; no stack traces)
@dataclass(frozen=True)
class IncidentRow:
    incident_id: str
    severity: str
    status: str
    service: str
    category: str
    title: str                         # already redacted at write time; sanitised again before display
    occurrences: int
    affected_users: int
    first_affected: tuple[int, ...]    # the first few Telegram IDs, nothing more
    first_seen_at: datetime
    last_seen_at: datetime
    activities: tuple[str, ...] = ()   # what affected learners were doing (short, redacted)


_ICON = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "⚪"}


def incident_ref(incident_id: str) -> str:
    return "INC-" + incident_id.replace("-", "")[:8].upper()


def incident_line(r: IncidentRow) -> str:
    from app.incidents.alert_text import safe_text

    ids = ", ".join(str(i) for i in r.first_affected[:3]) or "none recorded"
    return (f"{_ICON.get(r.severity, '⚪')} <b>{_e(r.severity).upper()}</b> · <code>{_e(incident_ref(r.incident_id))}</code> · {_e(r.status)}\n"
            f"{_e(safe_text(r.title, 100))}\n"
            f"{_e(r.service)} · seen ×{r.occurrences} · {r.affected_users} learner(s) affected\n"
            f"First affected IDs: {_e(ids)}")


def incident_list_text(rows: list[IncidentRow]) -> str:
    if not rows:
        return "No open incidents. 🎉"
    return "<b>Open incidents</b>\n\n" + "\n\n".join(incident_line(r) for r in rows) + "\n\nOpen one: /incidents &lt;INC-reference&gt;"


def incident_detail_text(r: IncidentRow) -> str:
    from app.incidents.alert_text import safe_text

    ids = ", ".join(str(i) for i in r.first_affected[:5]) or "none recorded"
    lines = [f"{_ICON.get(r.severity, '⚪')} <b>Incident {_e(incident_ref(r.incident_id))}</b>",
             f"Severity: {_e(r.severity)} · Status: {_e(r.status)}", f"Issue: {_e(safe_text(r.title, 200))}",
             f"Service: {_e(r.service)} ({_e(r.category)})", f"Seen {r.occurrences}× · {r.affected_users} learner(s) affected",
             f"First affected IDs: {_e(ids)}", f"First seen: {_e(fmt_time(r.first_seen_at))}", f"Last seen: {_e(fmt_time(r.last_seen_at))}"]
    if r.activities:
        lines.append("Learners were doing: " + _e("; ".join(safe_text(a, 60) for a in r.activities[:3])))
    lines.append("\nTechnical details stay out of Telegram. Find them in the server logs with the correlation ID shown by /errors.")
    return "\n".join(lines)
