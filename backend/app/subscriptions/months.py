"""Calendar-month arithmetic in ONE place (Lagos local time). Stdlib only.

Rules (tested in tests/test_n5_pure.py):
  * "3 months" means three CALENDAR months, never 90 days.
  * Same local time of day; the day of month is clamped to the target month's length (31 Aug + 3 -> 30 Nov).
  * `anchor_day` remembers the original day so repeated stacking does not drift (31 Aug -> 30 Nov -> 28 Feb -> 31 May).
  * Stacking on an ACTIVE subscription extends from its current expiry; an expired one restarts from now.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

LAGOS = ZoneInfo("Africa/Lagos")


def to_lagos(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise ValueError("timezone-aware datetime required")
    return moment.astimezone(LAGOS)


def add_calendar_months(moment: datetime, months: int, anchor_day: int | None = None) -> datetime:
    """Return `moment` + `months` calendar months, as UTC. Works in Lagos local time."""
    if months < 0:
        raise ValueError("months must not be negative")
    local = to_lagos(moment)
    index = local.month - 1 + months
    year, month = local.year + index // 12, index % 12 + 1
    day = min(anchor_day or local.day, calendar.monthrange(year, month)[1])
    shifted = local.replace(year=year, month=month, day=day)
    return shifted.astimezone(timezone.utc)


@dataclass(frozen=True)
class Period:
    starts_at: datetime
    expires_at: datetime
    anchor_day: int
    stacked: bool          # True when an active subscription was extended


def compute_period(now: datetime, months: int, *, current_expires_at: datetime | None = None,
                   current_starts_at: datetime | None = None, current_anchor_day: int | None = None) -> Period:
    """New or extended subscription window. `current_*` describe an existing ACTIVE subscription (or None)."""
    if current_expires_at is not None and current_expires_at > now:
        anchor = current_anchor_day or to_lagos(current_expires_at).day
        return Period(current_starts_at or now, add_calendar_months(current_expires_at, months, anchor), anchor, True)
    anchor = to_lagos(now).day
    return Period(now, add_calendar_months(now, months, anchor), anchor, False)


def format_expiry(moment: datetime) -> str:
    """'2 Feb 2027, 14:35' in Lagos time (what the learner sees)."""
    local = to_lagos(moment)
    return f"{local.day} {local:%b} {local.year}, {local:%H:%M}"


def format_date(moment: datetime) -> str:
    local = to_lagos(moment)
    return f"{local.day} {local:%b} {local.year}"


def days_until(expires_at: datetime, now: datetime) -> int:
    """Whole Lagos calendar days from today to the expiry date (0 = expires today)."""
    return (to_lagos(expires_at).date() - to_lagos(now).date()).days
