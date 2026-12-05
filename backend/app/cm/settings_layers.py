"""Settings resolution. Pure.

Order, lowest to highest (section 'Behaviour' of Phase 0):
    code defaults  <  global rows  <  chat rows  <  admin overrides
A key that is absent in a layer falls through to the layer below. An override can carry an expiry.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.cm.constants import DEFAULT_SETTINGS, GLOBAL_SCOPE


@dataclass(frozen=True)
class SettingRow:
    scope: str                       # "global" or str(chat_id)
    key: str
    value: Any
    is_override: bool = False
    expires_at: datetime | None = None


def resolve(key: str, chat_id: int | None, rows: list[SettingRow], now: datetime) -> Any:
    chat_scope = str(chat_id) if chat_id is not None else None
    live = [r for r in rows if r.key == key and (r.expires_at is None or r.expires_at > now)]

    def pick(scope: str | None, override: bool):
        for r in live:
            if r.scope == scope and r.is_override == override:
                return True, r.value
        return False, None

    layers = [(chat_scope, True), (GLOBAL_SCOPE, True), (chat_scope, False), (GLOBAL_SCOPE, False)]
    for scope, override in layers:
        if scope is None:
            continue
        found, value = pick(scope, override)
        if found:
            return value
    return DEFAULT_SETTINGS.get(key)


def resolve_all(chat_id: int | None, rows: list[SettingRow], now: datetime) -> dict[str, Any]:
    keys = set(DEFAULT_SETTINGS) | {r.key for r in rows}
    return {k: resolve(k, chat_id, rows, now) for k in sorted(keys)}


# ---- validation of what an admin types
def valid_timezone(name: str | None) -> bool:
    if not name or not isinstance(name, str):
        return False
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def parse_clock(value: str) -> time:
    """'06:00' -> time(6, 0). Raises ValueError for anything else."""
    parts = str(value).strip().split(":")
    if len(parts) != 2 or not all(p.isdigit() and len(p) == 2 for p in parts):
        raise ValueError("Use HH:MM, for example 06:00.")
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError("Use HH:MM, for example 06:00.")
    return time(h, m)


def schedules_active(timezone_name: str | None) -> bool:
    """Open item 1: no schedule may run for a chat until its timezone is set and valid."""
    return valid_timezone(timezone_name)


def local_now(timezone_name: str, utc_now: datetime) -> datetime:
    return utc_now.astimezone(ZoneInfo(timezone_name))


# key -> (validator returning the cleaned value, or raising ValueError). Unknown keys are rejected.
def _int_range(lo: int, hi: int):
    def check(v):
        if isinstance(v, bool) or not str(v).strip().lstrip("-").isdigit() or not lo <= int(v) <= hi:
            raise ValueError(f"Enter a whole number from {lo} to {hi}.")
        return int(v)
    return check


def _clock(v):
    if v in (None, ""):
        return None
    parse_clock(v)                                  # raises ValueError for anything but HH:MM
    return str(v).strip()


def _weekday(v):
    if str(v).strip().lower() not in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"):
        raise ValueError("Choose a weekday.")
    return str(v).strip().lower()


def _bool(v):
    if isinstance(v, bool):
        return v
    if str(v).lower() in ("1", "true", "on", "yes"):
        return True
    if str(v).lower() in ("0", "false", "off", "no", ""):
        return False
    raise ValueError("Choose on or off.")


def _assignment_table(v):
    if not isinstance(v, list) or not v:
        raise ValueError("The assignment table needs at least one band.")
    out = []
    for band in v:
        try:
            pct, n = int(band["min_pct"]), int(band["questions"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("Each band needs min_pct and questions.") from None
        if not (0 <= pct <= 100 and 1 <= n <= 50):
            raise ValueError("min_pct is 0-100 and questions is 1-50.")
        out.append({"min_pct": pct, "questions": n})
    out.sort(key=lambda b: -b["min_pct"])
    if out[-1]["min_pct"] != 0:
        raise ValueError("The lowest band must start at 0 so every score has a size.")
    return out


def _iso_date(v):
    if v in (None, ""):
        return None
    from datetime import date

    try:
        return date.fromisoformat(str(v).strip()).isoformat()
    except ValueError:
        raise ValueError("Use a date as YYYY-MM-DD, for example 2026-12-05.") from None


def _choice(*allowed: str):
    def check(v):
        if str(v).strip().lower() not in allowed:
            raise ValueError("Choose one of: " + ", ".join(allowed) + ".")
        return str(v).strip().lower()
    return check


VALIDATORS = {
    **{k: _clock for k in DEFAULT_SETTINGS if k.startswith("schedule.") and k.endswith(("_of_day", "review", "reminder", "start", "_time"))},
    "schedule.group.mock_test_weekday": lambda v: _weekday(v),
    "schedule.group.exam_every_weeks": _int_range(1, 12),
    "mastery_threshold": _int_range(1, 100),
    "min_responders": _int_range(1, 500),
    "max_reteach_loops": _int_range(0, 10),
    "post_part_gap_seconds": _int_range(0, 3600),
    "repetition_days": _int_range(1, 3650),
    "preflight_lead_minutes": _int_range(1, 1440),
    "preflight_lead_minutes_tests": _int_range(60, 10080),
    "class_cap_minutes": _int_range(15, 720),
    "sound_lesson_cap_minutes": _int_range(15, 720),
    "retention_months": _int_range(1, 120),
    "question_seconds": _int_range(15, 600),                # Telegram allows a poll to stay open for 5 to 600 seconds
    "assignment_table": _assignment_table,
    "paused": _bool,
    "channel.word_of_day.paused": _bool,
    "channel.idiom_of_day.paused": _bool,
    "channel.post_catchup_minutes": _int_range(0, 1440),
    "channel.runway_warning_days": _int_range(1, 60),
    "group.activate_any_adder": _bool,
    "class.paused": _bool,
    "class.start_catchup_minutes": _int_range(0, 240),
    "class.analysis_enabled": _bool,
    "class.announce_mistakes": _bool,
    "class.mistake_min_count": _int_range(1, 50),
    "class.feedback_daily_cap": _int_range(0, 20),
    "class.runway_warning_days": _int_range(1, 60),
    "channel.sound_of_day.paused": _bool,
    "sound.lesson_enabled": _bool,
    "sound.paused": _bool,
    "sound.lesson_delay_minutes": _int_range(0, 180),
    "sound.start_catchup_minutes": _int_range(0, 240),
    "sound.auto_continue": _bool,
    "sound.max_continuations": _int_range(0, 5),
    "sound.lock": _bool,
    "assignment.paused": _bool,
    "assignment.group_review": _bool,
    "assignment.private_results": _bool,
    "assignment.review_questions": _int_range(0, 10),
    "schedule.group.exam_time": _clock,
    "exam.first_date": _iso_date,
    "test.paused": _bool,
    "test.auto_release": _bool,
    "test.lookback_days": _int_range(1, 31),
    "test.leaderboard": _choice("names", "ranks", "off"),
    "test.leaderboard_size": _int_range(1, 50),
    "test.start_catchup_minutes": _int_range(0, 1440),
    "mock.enabled": _bool,
    "mock.question_count": _int_range(5, 60),
    "mock.duration_minutes": _int_range(5, 240),
    "mock.pass_mark": _int_range(1, 100),
    "mock.window_hours": _int_range(1, 336),
    "mock.instant_score": _bool,
    "mock.grace_seconds": _int_range(0, 300),
    "exam.enabled": _bool,
    "exam.question_count": _int_range(40, 60),
    "exam.duration_minutes": _int_range(10, 360),
    "exam.pass_mark": _int_range(1, 100),
    "exam.window_hours": _int_range(1, 336),
    "exam.instant_score": _bool,
    "exam.grace_seconds": _int_range(0, 300),
    "exam.replaces_mock": _bool,
    "schedule.group.report_time": _clock,
    "report.enabled": _bool,
    "report.week.enabled": _bool,
    "report.month.enabled": _bool,
    "report.paused": _bool,
    "report.private": _bool,
    "report.post_group": _bool,
    "report.catchup_hours": _int_range(0, 720),
    "report.history_periods": _int_range(0, 24),
    "report.concepts_shown": _int_range(0, 10),
    "leaderboard.display": _choice("names", "ranks", "off"),
    "leaderboard.basis": _choice("correct", "accuracy"),
    "leaderboard.size": _int_range(1, 50),
    "leaderboard.min_answers": _int_range(1, 500),
    "retention.enabled": _bool,
}
# Only these may be written to the chat's own row; the timezone lives on the chat itself (cm_chats.timezone).
