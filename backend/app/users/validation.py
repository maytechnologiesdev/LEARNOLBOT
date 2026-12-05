"""Pure validation/parsing for learner preferences. Stdlib only."""
from __future__ import annotations

from datetime import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.errors import ValidationFailure

#: Curated choices shown as buttons (label, IANA name). Any valid IANA name is accepted by the service.
TIMEZONE_CHOICES: tuple[tuple[str, str], ...] = (
    ("Lagos (WAT)", "Africa/Lagos"),
    ("Accra (GMT)", "Africa/Accra"),
    ("Nairobi (EAT)", "Africa/Nairobi"),
    ("Johannesburg (SAST)", "Africa/Johannesburg"),
    ("Cairo (EET)", "Africa/Cairo"),
    ("London", "Europe/London"),
    ("Dubai (GST)", "Asia/Dubai"),
    ("New York", "America/New_York"),
)

#: Delivery time presets shown as buttons, as "HHMM" (colon-free so it fits compact callback data).
DELIVERY_TIME_PRESETS: tuple[str, ...] = ("0600", "0700", "0800", "0900", "1200", "1500",
                                          "1800", "1900", "2000", "2100", "2200")


def parse_delivery_time(value: str) -> time:
    """Accept "HH:MM" or "HHMM". Raises ValidationFailure with a friendly message otherwise."""
    raw = (value or "").strip()
    digits = raw.replace(":", "")
    if len(digits) != 4 or not digits.isdigit() or (":" in raw and raw.count(":") != 1):
        raise ValidationFailure("Please choose a time like 08:00.")
    hour, minute = int(digits[:2]), int(digits[2:])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValidationFailure("Please choose a time like 08:00.")
    return time(hour, minute)


def format_time(value: time) -> str:
    return f"{value.hour:02d}:{value.minute:02d}"


def validate_timezone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValidationFailure("That timezone is not recognised. Please pick one from the list.") from None
    return name


def timezone_label(name: str) -> str:
    return next((label for label, iana in TIMEZONE_CHOICES if iana == name), name)


def daily_word_options(limit: int, max_buttons: int = 10) -> list[int]:
    """The daily word counts a learner may pick, never above the plan limit."""
    return list(range(1, max(1, min(limit, max_buttons)) + 1))


def validate_daily_word_count(count: int, limit: int) -> int:
    if isinstance(count, bool) or not isinstance(count, int) or not (1 <= count <= limit):
        raise ValidationFailure(f"Please choose between 1 and {limit} words per day.")
    return count
