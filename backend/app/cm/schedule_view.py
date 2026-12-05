"""Phase 9: the Upcoming schedule view of the Health Centre. Pure: facts about each chat in, a list of dated items out.

For the next 24 hours and the next 7 days it lists every activity of app/cm/activities.py that the settings call for, marked
  ready     nothing stands in its way as far as can be seen,
  at_risk   something is wrong but it can still run (the last preflight warned, or content is running low),
  blocked   it will not run as things are (paused, the bot cannot act, no content, the last preflight failed),
with the REASON in words. A preflight that has already run is believed; before it runs, the view judges from what it can see now (the chat, the pause switches and the
days of approved content left), so a missing item shows as blocked days ahead, not an hour before.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from app.cm import report_rules as RR
from app.cm import test_rules as TR
from app.cm.activities import ACTIVITIES, Activity
from app.cm.channel_rules import local_today, post_instant
from app.cm.settings_layers import valid_timezone

READY, AT_RISK, BLOCKED = "ready", "at_risk", "blocked"
_RANK = {READY: 0, AT_RISK: 1, BLOCKED: 2}


@dataclass(frozen=True)
class ChatFacts:
    chat_id: int
    title: str
    kind: str                                   # 'channel' | 'group'
    tz: str | None
    cfg: dict
    ok: bool = True                             # the bot can act in this chat (an admin there, not removed, not disconnected)
    ok_reason: str = ""
    active: bool = True                         # the chat is switched on (a group can be registered but off)
    pre: dict = field(default_factory=dict)     # (activity, local date) -> (status, reason): the last preflight recorded
    runway: dict = field(default_factory=dict)  # runway key -> days of approved content (absent = not measured)


@dataclass(frozen=True)
class Item:
    when: datetime
    chat_id: int
    chat: str
    activity: str
    label: str
    status: str
    reason: str


def replace_facts(c: ChatFacts, **kw) -> ChatFacts:
    from dataclasses import replace

    return replace(c, **kw)


def _worse(a: tuple[str, str], b: tuple[str, str]) -> tuple[str, str]:
    return b if _RANK[b[0]] > _RANK[a[0]] else a


def _judge(c: ChatFacts, act: Activity, day: date, offset: int) -> tuple[str, str]:
    """`offset` is how many local days ahead of today the item is (0 = today)."""
    if not c.ok:
        return BLOCKED, c.ok_reason or "the bot cannot act in this chat"
    if not c.active:
        return BLOCKED, "this group is switched off"
    for k in act.pause_keys:
        if k == "retention.enabled":
            if not c.cfg.get(k, True):
                return BLOCKED, "the daily retention run is switched off"
        elif c.cfg.get(k):
            return BLOCKED, f"paused ({k})"
    if act.key == "report" and not RR.enabled("week", c.cfg) and not RR.enabled("month", c.cfg):
        return BLOCKED, "reports are switched off"
    status = (READY, "")
    stored = c.pre.get((act.preflight or act.covered_by, day))
    if stored:
        s, why = stored
        if s in (BLOCKED, AT_RISK):
            status = _worse(status, (s, why or f"the last preflight said {s.replace('_', ' ')}"))
    elif act.runway and act.runway in c.runway:
        left = int(c.runway[act.runway])
        if offset >= left:
            status = _worse(status, (BLOCKED, f"no approved content for that day ({left} day(s) of content left)"))
        elif left - offset < int(c.cfg.get("channel.runway_warning_days", 3)):
            status = _worse(status, (AT_RISK, f"only {left - offset} day(s) of approved content would be left"))
    return status


def _clock_items(c: ChatFacts, act: Activity, today: date, days: int):
    clock = c.cfg.get(act.time_key) if act.time_key else None
    if not clock or not c.tz:
        return
    for i in range(days):
        yield post_instant(today + timedelta(days=i), str(clock), c.tz), today + timedelta(days=i), i


def _occurrences(c: ChatFacts, act: Activity, now: datetime, today: date):
    """(instant, local date, days ahead) of every time `act` is called for in `c` in the next 8 local days."""
    cfg = c.cfg
    if act.key in ("mock", "exam"):
        for kind, d in TR.planned_days(today, cfg):
            clock = TR.clock_for(kind, cfg) if kind == act.key else None
            if clock:
                yield post_instant(d, clock, c.tz), d, (d - today).days
    elif act.key == "report":                                              # a week is reported on the Monday after it, a month on the 1st after it
        clock = RR.clock_of(cfg)
        for i in range(8):
            d = today + timedelta(days=i)
            if clock and ((d.weekday() == 0 and RR.enabled("week", cfg)) or (d.day == 1 and RR.enabled("month", cfg))):
                yield post_instant(d, clock, c.tz), d, i
    elif act.key == "retention":
        for i in range(8):
            d = now.date() + timedelta(days=i)
            yield datetime(d.year, d.month, d.day, 2, 30, tzinfo=now.tzinfo), d, i
    elif act.key in ("class_topic", "takeaway", "sound_lesson"):          # they follow another activity: shown just after it
        base = {"class_topic": "schedule.group.review", "takeaway": "schedule.group.class_start", "sound_lesson": "schedule.channel.sound_of_day"}[act.key]
        if cfg.get(base) and not (act.key == "sound_lesson" and not cfg.get("sound.lesson_enabled", True)):
            shift = {"class_topic": 1, "takeaway": 0, "sound_lesson": int(cfg.get("sound.lesson_delay_minutes", 15))}[act.key]
            for i in range(8):
                d = today + timedelta(days=i)
                yield post_instant(d, str(cfg[base]), c.tz) + timedelta(minutes=shift), d, i
    elif act.time_key and cfg.get(act.time_key):
        for i in range(8):
            d = today + timedelta(days=i)
            yield post_instant(d, str(cfg[act.time_key]), c.tz), d, i


def build(chats: list[ChatFacts], now: datetime, horizon_hours: int = 24 * 7) -> list[Item]:
    end, items = now + timedelta(hours=horizon_hours), []
    for c in chats:
        if not c.tz or not valid_timezone(c.tz):
            continue
        today = local_today(now, c.tz)
        for act in ACTIVITIES:
            if act.scope != c.kind:
                continue
            for when, d, offset in _occurrences(c, act, now, today):
                if now - timedelta(minutes=30) <= when <= end:
                    status, why = _judge(c, act, d, offset)
                    items.append(Item(when, c.chat_id, c.title, act.key, act.label, status, why))
    return sorted(items, key=lambda i: (i.when, i.chat_id, i.activity))


def within(items: list[Item], now: datetime, hours: int) -> list[Item]:
    return [i for i in items if i.when <= now + timedelta(hours=hours)]


def worst(items: list[Item]) -> str:
    return max((i.status for i in items), key=_RANK.__getitem__, default=READY)
