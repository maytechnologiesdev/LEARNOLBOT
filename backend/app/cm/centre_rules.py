"""Admin Audit & Health Centre: what the pages show. Pure: numbers and findings in, rows out.

Three things are built here from what the other modules already measure:
  areas()       the one red / amber / green summary of section 1 of the document: the bot, the channel, the group, the schedule, content, jobs and integrations.
  indicators()  the live indicators of section 3, one row each, with their value in words and their own colour.
  lock_rows()   the groups locked right now and for how long (the page puts an Unlock now button on each).
The colour of a row comes from the SAME findings that raise the alerts (health_rules.evaluate), so a row is never green while its alert is open.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from app.cm import health_rules as HR
from app.cm.health import AMBER, GREEN, RED, Component

AREA_ORDER = ("bot", "channel", "group", "schedule", "content", "jobs", "integrations")
AREA_LABEL = {"bot": "The bot", "channel": "The channel", "group": "The group", "schedule": "The schedule", "content": "Content", "jobs": "Jobs", "integrations": "Integrations"}
_RANK = {GREEN: 0, AMBER: 1, RED: 2}

#: which area each Overview component belongs to (a component not listed here is shown under 'group' when a group made it, else under 'bot')
COMPONENT_AREA = {
    "Bot traffic": "bot", "Chats": "bot",
    "Channel posts": "channel",
    "Groups": "group", "Sessions": "group", "Classroom lock": "group", "Locks": "group", "Daily class": "group", "Take-away assignments": "group",
    "Sound of the Day lessons": "group", "Mock tests and examinations": "group", "Reports and leaderboards": "group", "Retention": "group",
    "Lesson plans": "content", "Word of the Day content": "content", "Idiom of the Day content": "content", "Sound of the Day content": "content",
    "Jobs": "jobs",
}
#: which area each Health Centre alert type belongs to
FINDING_AREA = {
    "bot_silent": "bot", "webhook_errors": "bot",
    "telegram_rate_limited": "integrations", "telegram_errors": "integrations", "pacing_degraded": "integrations",
    "ai_errors": "integrations", "ai_quota": "integrations", "ai_slow": "integrations",
    "db_slow": "integrations", "disk_low": "integrations", "memory_low": "integrations", "load_high": "integrations",
    "queue_backlog": "jobs", "jobs_retrying_many": "jobs",
    "session_stalled": "group", "carryover_waiting": "group", "lock_too_long": "group",
    "content_runway_low": "content", "content_runway_empty": "content", "content_review_waiting": "content",
    "engagement_drop": "group", "engagement_undelivered": "group",
}
_SEV_COLOUR = {HR.INFO: GREEN, HR.WARNING: AMBER, HR.CRITICAL: RED}


@dataclass(frozen=True)
class Area:
    key: str
    label: str
    status: str
    reasons: tuple[str, ...]


def _worse(a: str, b: str) -> str:
    return b if _RANK[b] > _RANK[a] else a


def areas(components: list[Component], findings: list[HR.Finding], schedule_items: list, open_alerts: list[dict] | None = None) -> list[Area]:
    """`schedule_items` are schedule_view.Item (only `.status`, `.label`, `.reason`, `.when` are read). `open_alerts` are {type, severity, chat_id, message} of the alerts still open."""
    status = {k: GREEN for k in AREA_ORDER}
    why: dict[str, list[str]] = {k: [] for k in AREA_ORDER}

    def put(area: str, colour: str, text: str) -> None:
        status[area] = _worse(status[area], colour)
        if colour != GREEN and text not in why[area]:
            why[area].append(text)

    for c in components:
        if c.name == "Alerts":
            continue                                           # open alerts are placed by their own type below
        put(COMPONENT_AREA.get(c.name, "group"), c.status, f"{c.name}: {c.detail}")
    for f in findings:
        put(FINDING_AREA.get(f.type, "integrations"), _SEV_COLOUR[f.severity], f.message)
    for a in open_alerts or []:                               # an alert raised by a flow (a dead job, a removed bot, a missed class) also counts, in the area of its type
        typ = str(a.get("type", ""))
        area = FINDING_AREA.get(typ) or ("channel" if typ.startswith(("word", "idiom", "sound", "post")) and a.get("chat_id") is None else
                                          "jobs" if "job" in typ else "bot" if typ.startswith(("bot", "webhook")) else "group")
        put(area, _SEV_COLOUR.get(str(a.get("severity")), AMBER), f"Open alert {typ.replace('_', ' ')}: {str(a.get('message', ''))[:160]}")
    for i in schedule_items:
        if i.status != "ready":
            put("schedule", RED if i.status == "blocked" else AMBER, f"{i.label} ({i.when:%d %b %H:%M} UTC): {i.reason or i.status.replace('_', ' ')}")
    return [Area(k, AREA_LABEL[k], status[k], tuple(why[k][:6])) for k in AREA_ORDER]


def headline(items: list[Area]) -> str:
    return max((a.status for a in items), key=_RANK.__getitem__, default=GREEN)


# ------------------------------------------------------------------ the live indicators of section 3
@dataclass(frozen=True)
class Row:
    group: str
    name: str
    value: str
    status: str                  # green | amber | red | grey (not measured)


def _fmt_minutes(m: float) -> str:
    m = int(m)
    return f"{m} minute(s)" if m < 120 else f"{m // 60} hour(s)"


def indicators(ind: dict, findings: list[HR.Finding]) -> list[Row]:
    """One row per indicator of the document's list. A missing number is shown as 'not measured yet', never as good."""
    colour_of: dict[str, str] = {}
    for f in findings:
        colour_of[f.type] = _worse(colour_of.get(f.type, GREEN), _SEV_COLOUR[f.severity])
    rows: list[Row] = []

    def add(group: str, name: str, value: str | None, *types: str, ok: str = GREEN) -> None:
        if value is None:
            rows.append(Row(group, name, "not measured yet", "grey"))
            return
        c = ok
        for t in types:
            c = _worse(c, colour_of.get(t, GREEN))
        rows.append(Row(group, name, value, c))

    g = "Bot"
    since = ind.get("minutes_since_update")
    add(g, "Last update received", (f"{_fmt_minutes(since)} ago" if since is not None else ("never" if ind.get("ever_received") is False else None)), "bot_silent")
    wh = ind.get("webhook")
    add(g, "Webhook", None if wh is None else ("not set" if not wh.get("url") else ("reporting an error" if wh.get("recent_error") else "no errors in the last hour")), "webhook_errors")
    add(g, "Updates waiting at Telegram", None if wh is None else str(int(wh.get("pending_update_count") or 0)), "webhook_errors")
    tg = ind.get("telegram")
    g = "Telegram"
    add(g, "Messages sent, last hour", None if tg is None else str(int(tg.get("sent", 0))))
    add(g, "Rate-limit answers, last hour", None if tg is None else str(int(tg.get("rate_limited", 0))), "telegram_rate_limited")
    add(g, "Failed or doubtful calls, last hour", None if tg is None else str(int(tg.get("rejected", 0)) + int(tg.get("ambiguous", 0))), "telegram_errors")
    add(g, "Send spacing", None if "pacing_degraded" not in ind else ("shared store lost: spacing per process only" if ind["pacing_degraded"] else "shared across processes"), "pacing_degraded")
    ai = ind.get("ai")
    g = "Content generation provider"
    add(g, "Calls, last hour", None if ai is None else str(int(ai.get("calls", 0))))
    add(g, "Errors, last hour", None if ai is None else str(int(ai.get("errors", 0))), "ai_errors")
    add(g, "Quota or busy answers, last hour", None if ai is None else str(int(ai.get("quota", 0))), "ai_quota")
    add(g, "Slow calls (over 20 seconds), last hour", None if ai is None else str(int(ai.get("slow", 0))), "ai_slow")
    g = "Database, queue, storage, server"
    add(g, "Database answer time", None if ind.get("db_ms") is None else f"{int(ind['db_ms'])} ms", "db_slow")
    add(g, "Jobs overdue", None if "jobs_overdue" not in ind else f"{int(ind['jobs_overdue'])} (oldest {_fmt_minutes(ind.get('oldest_overdue_minutes', 0))})", "queue_backlog")
    add(g, "Disk free", None if ind.get("disk_free_pct") is None else f"{ind['disk_free_pct']:.0f}%", "disk_low")
    add(g, "Memory available", None if ind.get("memory_free_pct") is None else f"{ind['memory_free_pct']:.0f}%", "memory_low")
    add(g, "Server load per CPU", None if ind.get("load_per_cpu") is None else f"{ind['load_per_cpu']:.1f}", "load_high")
    g = "Jobs"
    dead, retry, stuck = int(ind.get("jobs_dead", 0)), int(ind.get("jobs_retrying", 0)), int(ind.get("jobs_stuck", 0))
    add(g, "Dead jobs", str(dead), ok=RED if dead else GREEN)
    add(g, "Waiting to retry", str(retry), "jobs_retrying_many")
    add(g, "Stuck (running past their lease)", str(stuck), ok=RED if stuck else GREEN)
    add(g, "Missed activities, last 7 days", str(int(ind.get("classes_missed_week", 0)) + int(ind.get("sound_missed_week", 0)) + int(ind.get("tests_missed_week", 0))),
        ok=AMBER if (ind.get("classes_missed_week", 0) or ind.get("sound_missed_week", 0) or ind.get("tests_missed_week", 0)) else GREEN)
    g = "Sessions and groups"
    add(g, "Sessions running", str(int(ind.get("sessions_running", 0))))
    add(g, "Sessions stalled", str(int(ind.get("sessions_stalled", 0))), "session_stalled")
    add(g, "Unfinished carry-overs", str(int(ind.get("sessions_unfinished", 0)) + int(ind.get("carryover_pending", 0)) + int(ind.get("sound_waiting", 0))), "carryover_waiting")
    add(g, "Groups locked right now", str(int(ind.get("locks_open", 0))), "lock_too_long")
    add(g, "Groups where the bot was removed", str(int(ind.get("groups_removed", 0))), ok=RED if ind.get("groups_removed") else GREEN)
    add(g, "Groups where the bot lost a right", str(int(ind.get("groups_not_ready", 0))), ok=RED if ind.get("groups_not_ready") else GREEN)
    g = "Content runway"
    for label, key in (("Word of the Day", "runway_word"), ("Idiom of the Day", "runway_idiom"), ("Sound of the Day", "runway_sound"), ("Daily class lessons", "classes_runway")):
        add(g, f"{label}: days of approved content", None if key not in ind else str(int(ind[key])), "content_runway_low", "content_runway_empty")
    add(g, "Items awaiting review", str(int(ind.get("items_awaiting_review", 0)) + int(ind.get("lessons_waiting", 0))), "content_review_waiting")
    add(g, "Repetition conflicts", str(int(ind.get("repetition_conflicts", 0))), "content_review_waiting")
    g = "Engagement"
    resp = ind.get("responders_by_class") or []
    add(g, "Learners who answered in the last class", None if not resp else str(int(resp[0])), "engagement_drop")
    add(g, "Learners who tapped but could not be sent the assignment or test", str(int(ind.get("assign_undelivered", 0)) + int(ind.get("tests_undelivered", 0))), "engagement_undelivered")
    return rows


# ------------------------------------------------------------------ groups locked right now
@dataclass(frozen=True)
class LockRow:
    chat_id: int
    title: str
    since: datetime
    minutes: int
    status: str                  # green: a class is running, amber: long, red: no class holds it or past any class
    why: str


def lock_rows(locks: list[tuple[int, str, datetime, bool]], now: datetime, cap_minutes: int = 240) -> list[LockRow]:
    """`locks` = (chat_id, title, locked_at, a class is running in it)."""
    out = []
    for chat_id, title, since, running in locks:
        mins = max(0, int((now - since).total_seconds() // 60))
        if not running:
            out.append(LockRow(chat_id, title, since, mins, RED, "no class is running in it, so nothing will open it again until you press Unlock now"))
        elif mins > cap_minutes + 30:
            out.append(LockRow(chat_id, title, since, mins, RED, f"locked longer than the {cap_minutes // 60}-hour class limit"))
        elif mins > cap_minutes - 30:
            out.append(LockRow(chat_id, title, since, mins, AMBER, "close to the class limit"))
        else:
            out.append(LockRow(chat_id, title, since, mins, GREEN, "a class is running"))
    return out


# ------------------------------------------------------------------ the audit log's date filter
def _day(text: str) -> date | None:
    try:
        return date.fromisoformat((text or "").strip())
    except ValueError:
        return None


def audit_window(now: datetime, days: int, date_from: str = "", date_to: str = "") -> tuple[datetime, datetime | None]:
    """(since, until) for the audit page and its export. A calendar range (UTC days, both ends included) wins over 'days back'; an unreadable date is ignored, never an error.
    A range given back to front is turned round."""
    a, b = _day(date_from), _day(date_to)
    if a and b and a > b:
        a, b = b, a
    since = datetime.combine(a, time.min, tzinfo=timezone.utc) if a else now - timedelta(days=max(1, min(int(days or 30), 365)))
    until = datetime.combine(b + timedelta(days=1), time.min, tzinfo=timezone.utc) if b else None
    return since, until


def preflight_reason(checks) -> str:
    """The reason a stored preflight gave, in words. Checks are stored as {id, status, detail, label}; a failed one is named before a warning."""
    for wanted in ("fail", "warn"):
        for c in checks or []:
            if isinstance(c, dict) and c.get("status") == wanted:
                text = str(c.get("detail") or c.get("label") or c.get("id") or "a check failed")
                return (f"{c['label']}: {text}" if c.get("label") and c.get("detail") else text)[:200]
    return ""
