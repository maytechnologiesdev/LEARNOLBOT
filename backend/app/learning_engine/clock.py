"""Learner-local time helpers. Pure, stdlib only."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

SLOT_MINUTES = 15          # the scheduler fires every 15 minutes; a learner is due in exactly one slot per day


def local_date(now_utc: datetime, tz_name: str) -> date:
    return now_utc.astimezone(ZoneInfo(tz_name)).date()


def in_delivery_slot(now_utc: datetime, tz_name: str, delivery: time, slot_minutes: int = SLOT_MINUTES) -> bool:
    """True when the learner's local time is within [delivery, delivery + slot). Lets a late cron run still catch them."""
    local = now_utc.astimezone(ZoneInfo(tz_name))
    start = datetime.combine(local.date(), delivery, tzinfo=ZoneInfo(tz_name))
    return start <= local < start + timedelta(minutes=slot_minutes)


def past_delivery_time(now_utc: datetime, tz_name: str, delivery: time) -> bool:
    local = now_utc.astimezone(ZoneInfo(tz_name))
    return local.time() >= delivery
