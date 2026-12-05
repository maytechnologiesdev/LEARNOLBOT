"""Incident severity escalation and alert de-duplication. Pure (no database): fully unit-tested.

Base severities come from the exception type (service.py). N6 adds ESCALATION to 'critical' from real impact:
many different learners hit by one incident, or one incident recurring many times, inside a window. Severity only ever
goes UP automatically; a person can resolve an incident but the code never downgrades it.
"""
from __future__ import annotations

from datetime import datetime, timedelta

RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}


def rank(severity: str) -> int:
    return RANK.get(severity, 1)


def escalate(current: str, *, affected_users: int, occurrences: int, users_threshold: int, occurrences_threshold: int) -> str:
    """'critical' when either threshold is reached inside the window, otherwise the current severity (never lower)."""
    if rank(current) >= RANK["critical"]:
        return current
    if users_threshold > 0 and affected_users >= users_threshold:
        return "critical"
    if occurrences_threshold > 0 and occurrences >= occurrences_threshold:
        return "critical"
    return current


def should_alert(severity: str, last_alerted_at: datetime | None, now: datetime, cooldown_minutes: int) -> bool:
    """Only critical incidents alert, and at most once per cooldown (the database makes the same decision atomically)."""
    if severity != "critical":
        return False
    return last_alerted_at is None or last_alerted_at <= now - timedelta(minutes=cooldown_minutes)
