"""Phase 1 decisions about WHEN and WHETHER to post. Pure: standard library only.

Nothing here reads a database or calls Telegram: the facts come in, a decision comes out.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc


@dataclass(frozen=True)
class Activity:
    kind: str                       # 'word' | 'idiom' | 'sound'  (also the content kind)
    label: str
    time_key: str                   # setting holding the HH:MM posting time
    pause_key: str                  # setting that pauses just this activity
    parts: int


ACTIVITIES: dict[str, Activity] = {
    "word": Activity("word", "Word of the Day", "schedule.channel.word_of_day", "channel.word_of_day.paused", 6),
    "idiom": Activity("idiom", "Idiom of the Day", "schedule.channel.idiom_of_day", "channel.idiom_of_day.paused", 5),
    "sound": Activity("sound", "Sound of the Day", "schedule.channel.sound_of_day", "channel.sound_of_day.paused", 6),      # Phase 6
}
SOUND_SLOT = ACTIVITIES["sound"]                                      # kept for the code that used the slot before Phase 6


# ------------------------------------------------------------------ time
def post_instant(day: date, clock: str, tz_name: str) -> datetime:
    """The UTC moment the chat's local `clock` ('06:00') happens on local `day`."""
    h, m = (int(x) for x in clock.split(":"))
    return datetime.combine(day, time(h, m), tzinfo=ZoneInfo(tz_name)).astimezone(UTC)


def local_today(now_utc: datetime, tz_name: str) -> date:
    return now_utc.astimezone(ZoneInfo(tz_name)).date()


def plan_days(now_utc: datetime, tz_name: str) -> list[date]:
    """Local today and tomorrow: tomorrow's jobs are queued ahead so a 60-minute preflight before a 00:30 post exists."""
    d = local_today(now_utc, tz_name)
    return [d, d + timedelta(days=1)]


def timing(now: datetime, post_at: datetime, catchup_minutes: int) -> str:
    """'early' (not yet due), 'on_time' (due, inside the catch-up window) or 'missed' (too late to post as today's)."""
    if now < post_at:
        return "early"
    return "on_time" if now <= post_at + timedelta(minutes=catchup_minutes) else "missed"


def window(activity: Activity, start: datetime, gap_seconds: int) -> tuple[datetime, datetime]:
    return start, start + timedelta(seconds=gap_seconds * (activity.parts - 1))


def clashes(day: date, tz_name: str, times: dict[str, str | None], gap_seconds: int) -> list[str]:
    """Activities whose staged posts would overlap on one day. `times` maps kind ('word', 'idiom', 'sound') to HH:MM."""
    acts = ACTIVITIES
    spans = []
    for kind, clock in times.items():
        if clock and kind in acts:
            s, e = window(acts[kind], post_instant(day, clock, tz_name), gap_seconds)
            spans.append((kind, s, e + timedelta(seconds=gap_seconds)))      # one gap of breathing room after the last part
    spans.sort(key=lambda x: x[1])
    out = []
    for (ka, sa, ea), (kb, sb, eb) in zip(spans, spans[1:]):
        if sb < ea:
            out.append(f"{acts[ka].label} ({sa.astimezone(ZoneInfo(tz_name)):%H:%M}) and {acts[kb].label} "
                       f"({sb.astimezone(ZoneInfo(tz_name)):%H:%M}) would overlap")
    return out


# ------------------------------------------------------------------ repetition
@dataclass(frozen=True)
class Use:
    item_id: int
    key: str
    on: date                         # the local date it was posted, or is scheduled to be posted
    state: str                       # 'published' | 'scheduled'


@dataclass(frozen=True)
class Repetition:
    blocked: bool
    reason: str = ""
    last_on: date | None = None
    available_from: date | None = None


def repetition_check(key: str, item_id: int, for_date: date, uses: list[Use], days: int) -> Repetition:
    """Blocked when the same word or idiom is posted, or already scheduled, less than `days` days from `for_date`.
    Exactly `days` days apart is allowed. The item's own schedule never blocks it."""
    worst: Use | None = None
    for u in uses:
        if u.key != key:
            continue
        if u.item_id == item_id and u.state == "scheduled":
            continue
        if abs((for_date - u.on).days) < days and (worst is None or u.on > worst.on):
            worst = u
    if worst is None:
        return Repetition(False)
    verb = "posted" if worst.state == "published" else "already scheduled"
    avail = worst.on + timedelta(days=days)
    return Repetition(True, f"it was {verb} on {worst.on:%d %B %Y}; the repetition period is {days} days, "
                            f"so it can be used again from {avail:%d %B %Y}", worst.on, avail)


@dataclass(frozen=True)
class Candidate:
    item_id: int
    status: str                      # 'approved' | 'scheduled'
    scheduled_for: date | None


def order_candidates(for_date: date, items: list[Candidate]) -> list[Candidate]:
    """Who goes first on `for_date`: the item scheduled for that day, then overdue scheduled items (oldest first), then
    approved items in the order they were added. Items reserved for a later day are left alone."""
    exact = [c for c in items if c.status == "scheduled" and c.scheduled_for == for_date]
    overdue = sorted((c for c in items if c.status == "scheduled" and c.scheduled_for and c.scheduled_for < for_date),
                     key=lambda c: (c.scheduled_for, c.item_id))
    free = sorted((c for c in items if c.status == "approved"), key=lambda c: c.item_id)
    return sorted(exact, key=lambda c: c.item_id) + overdue + free


def project(days: list[date], items: list[Candidate]) -> dict[date, int | None]:
    """The item each upcoming day would use: its own scheduled item, else the next free approved one."""
    taken: set[int] = set()
    out: dict[date, int | None] = {}
    sched = {c.scheduled_for: c for c in items if c.status == "scheduled" and c.scheduled_for}
    free = [c for c in sorted(items, key=lambda c: c.item_id) if c.status == "approved"]
    for d in days:
        if d in sched:
            out[d] = sched[d].item_id
            taken.add(sched[d].item_id)
    for d in days:
        if d in out:
            continue
        pick = next((c for c in free if c.item_id not in taken), None)
        out[d] = pick.item_id if pick else None
        if pick:
            taken.add(pick.item_id)
    return out


def runway_days(usable_items: int) -> int:
    """One post per day per activity, so each usable (approved or scheduled, not repeated) item is one day of runway."""
    return max(0, usable_items)


# ------------------------------------------------------------------ preflight
@dataclass(frozen=True)
class PreflightFacts:
    kind: str
    enabled: bool                    # a posting time is set (an empty time means the activity is off)
    timezone_valid: bool
    paused: bool
    bot: str                         # 'ok' | 'not_admin' | 'cannot_post' | 'unknown'
    bot_detail: str = ""
    webhook: str = "n/a"             # 'ok' | 'errors' | 'n/a' | 'unknown'
    webhook_detail: str = ""
    item: str = "none"               # 'ready' | 'none' | 'flagged' | 'repeated' | 'invalid'
    item_label: str = ""
    item_detail: str = ""
    audio: str = "n/a"               # 'present' | 'missing' | 'n/a'
    clash: tuple[str, ...] = ()
    runway: int = 0
    runway_warning_days: int = 3


@dataclass(frozen=True)
class Check:
    id: str
    status: str                      # 'pass' | 'warn' | 'fail' | 'skip'
    detail: str
    label: str


# check id -> (alert type suffix, severity when it fails, severity when it only warns). The alert type is f"{kind}_{suffix}".
ALERTS = {
    "schedule": ("schedule_invalid", "critical", "warning"),
    "bot": ("bot_cannot_post", "critical", "warning"),
    "webhook": ("webhook_errors", "warning", "warning"),
    "content": ("content_missing", "critical", "warning"),
    "audio": ("audio_missing", "warning", "warning"),
    "clash": ("schedule_clash", "warning", "warning"),
    "runway": ("runway_low", "warning", "warning"),
}


def evaluate(f: PreflightFacts) -> list[Check]:
    """The preflight list of the Health Centre, for the checks that exist in Phase 1."""
    label = ACTIVITIES[f.kind].label
    out: list[Check] = []

    def add(id_: str, status: str, detail: str, name: str) -> None:
        out.append(Check(id_, status, detail, name))

    if not f.timezone_valid:
        add("schedule", "fail", "The channel has no valid timezone, so no schedule can run.", "Timezone and schedule")
    elif not f.enabled:
        add("schedule", "skip", f"{label} is switched off (no posting time is set).", "Timezone and schedule")
    else:
        add("schedule", "pass", "Timezone and posting time are valid.", "Timezone and schedule")
    if not f.enabled or not f.timezone_valid:
        return out
    if f.paused:
        add("paused", "fail", "Automatic publishing is paused, so nothing will be posted until it is resumed.", "Not paused")
    else:
        add("paused", "pass", "Automatic publishing is on.", "Not paused")
    bots = {"ok": ("pass", "The bot is an admin and can post."),
            "not_admin": ("fail", f"The bot is not an admin of the channel. {f.bot_detail}".strip()),
            "cannot_post": ("fail", f"The bot is an admin but may not post messages. {f.bot_detail}".strip()),
            "unknown": ("warn", f"Telegram could not be reached to check the bot's rights. {f.bot_detail}".strip())}
    st, detail = bots.get(f.bot, bots["unknown"])
    add("bot", st, detail, "Bot online with posting rights")
    if f.webhook == "errors":
        add("webhook", "warn", f"Telegram reports problems delivering updates. {f.webhook_detail}".strip(), "Bot receiving updates")
    elif f.webhook == "unknown":
        add("webhook", "warn", "The webhook state could not be read.", "Bot receiving updates")
    else:
        add("webhook", "pass", "No webhook errors reported.", "Bot receiving updates")
    content = {"ready": ("pass", f"Ready: {f.item_label}."),
               "none": ("fail", "There is no approved item for this day. Approve one, or nothing will be posted."),
               "flagged": ("fail", f"{f.item_label} is flagged and waits for admin review. {f.item_detail}".strip()),
               "repeated": ("fail", f"{f.item_label} was used too recently. {f.item_detail}".strip()),
               "invalid": ("fail", f"{f.item_label} has problems that stop it being posted. {f.item_detail}".strip())}
    st, detail = content.get(f.item, content["none"])
    add("content", st, detail, "Content ready and approved")
    if f.audio == "missing":
        add("audio", "warn", "No audio is attached. The post will go out without it.", "Audio ready")
    elif f.audio == "present":
        add("audio", "pass", "Audio is attached.", "Audio ready")
    if f.clash:
        add("clash", "warn", "; ".join(f.clash) + ".", "No schedule clash")
    else:
        add("clash", "pass", "No overlap with another channel activity.", "No schedule clash")
    if f.runway < f.runway_warning_days:
        add("runway", "warn", f"Only {f.runway} day(s) of approved {label} content remain (warning below {f.runway_warning_days}).",
            "Content runway")
    else:
        add("runway", "pass", f"{f.runway} days of approved content remain.", "Content runway")
    return out


def plan_status(checks: list[Check]) -> str:
    """'blocked' if any check failed, 'at_risk' if any warned, else 'ready'."""
    if any(c.status == "fail" for c in checks):
        return "blocked"
    return "at_risk" if any(c.status == "warn" for c in checks) else "ready"


def alert_for(kind: str, check: Check) -> tuple[str, str] | None:
    """(alert type, severity) for a failed or warning check; None for a pass or skip, or for 'paused' (intentional)."""
    if check.status in ("pass", "skip") or check.id not in ALERTS:
        return None
    suffix, on_fail, on_warn = ALERTS[check.id]
    return f"{kind}_{suffix}", on_fail if check.status == "fail" else on_warn


def alert_types(kind: str) -> list[str]:
    return [f"{kind}_{v[0]}" for v in ALERTS.values()]
