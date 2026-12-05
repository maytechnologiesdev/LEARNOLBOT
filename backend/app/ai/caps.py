"""Per-tier daily AI caps (spec L4 item 1 / tests: caps enforced per tier). Pure, stdlib only."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

FREE, PRO = "free", "pro"
SENTENCE_FEATURES = ("sentence", "explain", "tutor", "advanced_quiz")


def cap_for_tier(tier: str, *, free_cap: int, pro_cap: int) -> int:
    return pro_cap if tier == PRO else free_cap


def day_bucket(now_utc: datetime, tz_name: str = "Africa/Lagos") -> str:
    """The learner's local calendar day, so the cap resets at their midnight, not UTC midnight."""
    return now_utc.astimezone(ZoneInfo(tz_name)).strftime("%Y%m%d")


def cap_key(user_key: str, bucket: str) -> str:
    return f"ai:cap:{user_key}:{bucket}"
