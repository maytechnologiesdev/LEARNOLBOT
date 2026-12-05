"""Alert grouping and the Telegram-to-Owner rule. Pure.

Repeats of the same alert (same type and chat) while one is still open are grouped into it: the count goes up, the
severity can only rise. The Owner is messaged for warning and critical alerts when a group is created, when its
severity rises, or when a critical one has been quiet for the cool-down. 'info' stays on the dashboard.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from app.cm.constants import SEVERITIES

REPEAT_NOTIFY_MINUTES = 60


def rank(severity: str) -> int:
    return SEVERITIES.index(severity)


def validate(severity: str, type_: str, message: str) -> None:
    if severity not in SEVERITIES:
        raise ValueError(f"severity must be one of {SEVERITIES}")
    if not type_ or len(type_) > 60 or not message:
        raise ValueError("an alert needs a type (60 characters at most) and a message")


def merged_severity(old: str, new: str) -> str:
    return new if rank(new) > rank(old) else old


def should_notify_owner(created: bool, old_severity: str | None, new_severity: str,
                        last_notified_at: datetime | None, now: datetime) -> bool:
    if new_severity == "info":
        return False
    if created:
        return True
    if old_severity is not None and rank(new_severity) > rank(old_severity):
        return True
    return (new_severity == "critical" and last_notified_at is not None
            and now - last_notified_at >= timedelta(minutes=REPEAT_NOTIFY_MINUTES))
