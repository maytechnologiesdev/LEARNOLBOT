"""Phase 9: the launch checklist, the required drills and the pilot week. Pure.

A checklist item is either AUTOMATIC (the system can see the answer: `evidence` says yes or no and why) or MANUAL (a person confirms it). Signing an automatic item is refused
while its evidence says no, so the checklist can never say "done" about something that is not. The launch is signed off when every item is signed.
The pilot week is judged by one rule from the build document: it finishes with NO UNRESOLVED ALERTS (warning or critical; an 'info' note does not count).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

PILOT_DAYS = 7
REQUIRED_DRILLS = {
    "class_kill": "Stop the server in the middle of a class, then start it again",
    "lock_kill": "Stop the server while the group is locked, then start it again",
    "exam_kill": "Stop the server in the middle of a mock test or examination, then start it again",
    "backup_restore": "Restore the latest database backup into a scratch database and open the dashboard on it",
}


@dataclass(frozen=True)
class Item:
    key: str
    label: str
    auto: bool = False


ITEMS: tuple[Item, ...] = (
    Item("timezones", "Every chat has a time zone", True),
    Item("bot_ready", "The bot is an admin with the right permissions in the channel and every group", True),
    Item("times_set", "The mock test time, the examination date and the report time are set", True),
    Item("content_runway", "At least 7 days of approved content for every daily activity", True),
    Item("no_alerts", "No unresolved warning or critical alert", True),
    Item("no_locks", "No group is locked", True),
    Item("drills", "The failure drills have all passed on the staging server", True),
    Item("pilot", "The pilot week finished with no unresolved alerts", True),
    Item("seed_content", "The first lessons, words, idioms and sounds were read by a person"),
    Item("learner_privacy", "The privacy notice and the retention period were read and agreed"),
    Item("contacts", "The alert contacts (who is told, in what order) are written down"),
)
BY_KEY = {i.key: i for i in ITEMS}


def evidence(ind: dict, latest_drills: dict[str, str], pilot_result: str | None) -> dict[str, tuple[bool, str]]:
    """(ok, why) for every automatic item. `ind` is the live counts; `latest_drills` maps a drill to its newest result ('passed'/'failed')."""
    missing = [k for k in REQUIRED_DRILLS if latest_drills.get(k) != "passed"]
    runway = [int(ind.get(k, 99)) for k in ("runway_word", "runway_idiom", "runway_sound", "classes_runway") if k in ind]
    return {
        "timezones": (not int(ind.get("chats_without_timezone", 0)), f"{ind.get('chats_without_timezone', 0)} chat(s) have no time zone"),
        "bot_ready": (not (int(ind.get("groups_not_ready", 0)) + int(ind.get("groups_removed", 0)) + int(ind.get("channel_not_ready", 0))), "the bot cannot act in some chat"),
        "times_set": (not int(ind.get("tests_unscheduled", 0)) and bool(ind.get("exam_date_set", True)) and bool(ind.get("report_time_set", True)), "a test, examination or report time is missing"),
        "content_runway": (bool(runway) and min(runway) >= 7, f"the shortest runway is {min(runway) if runway else 0} day(s)"),
        "no_alerts": (not int(ind.get("alerts_open_serious", 0)), f"{ind.get('alerts_open_serious', 0)} unresolved warning/critical alert(s)"),
        "no_locks": (not int(ind.get("locks_open", 0)), f"{ind.get('locks_open', 0)} group(s) are locked"),
        "drills": (not missing, "not passed yet: " + ", ".join(missing)),
        "pilot": (pilot_result == "passed", f"the pilot is {pilot_result or 'not started'}"),
    }


def can_sign(key: str, ev: dict[str, tuple[bool, str]]) -> tuple[bool, str]:
    if key not in BY_KEY:
        return False, "That item does not exist."
    if BY_KEY[key].auto and not ev[key][0]:
        return False, f"This cannot be signed yet: {ev[key][1]}."
    return True, ""


def launch_ready(signed: set[str]) -> bool:
    return all(i.key in signed for i in ITEMS)


# ------------------------------------------------------------------ the pilot week
@dataclass(frozen=True)
class PilotDay:
    day: int
    date: str
    opened: int
    resolved: int


@dataclass(frozen=True)
class PilotResult:
    status: str                      # running | passed | failed
    days: list[PilotDay]
    unresolved: list[str]
    day_no: int


def evaluate_pilot(start: datetime, now: datetime, alerts: list[dict]) -> PilotResult:
    """`alerts`: dicts with severity, type, created_at, resolved_at (None = still open). Only alerts raised during the pilot or still open count."""
    end = start + timedelta(days=PILOT_DAYS)
    serious = [a for a in alerts if a["severity"] in ("warning", "critical") and (a["resolved_at"] is None or a["resolved_at"] >= start) and a["created_at"] < end]
    days = []
    for i in range(PILOT_DAYS):
        lo, hi = start + timedelta(days=i), start + timedelta(days=i + 1)
        days.append(PilotDay(i + 1, lo.date().isoformat(), sum(1 for a in serious if lo <= a["created_at"] < hi),
                             sum(1 for a in serious if a["resolved_at"] and lo <= a["resolved_at"] < hi)))
    unresolved = [f"{a['type']} ({a['severity']})" for a in serious if a["resolved_at"] is None]
    day_no = min(PILOT_DAYS, max(1, int((now - start).total_seconds() // 86400) + 1))
    if now < end:
        return PilotResult("running", days, unresolved, day_no)
    return PilotResult("failed" if unresolved else "passed", days, unresolved, PILOT_DAYS)
