"""Spaced repetition v1 (SM-2 style). Pure, stdlib only. Parameters come from system_settings (see SrsParams.from_settings).

Rules (spec N4 item 5): a failure shortens the interval, a success lengthens it, and mastery needs several
SPACED successes in a row (consecutive successes AND a long enough interval), never a single lucky answer.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta


@dataclass(frozen=True)
class SrsParams:
    ease_start: float = 2.5
    ease_min: float = 1.3
    ease_fail_penalty: float = 0.2
    ease_success_bonus: float = 0.05
    first_interval_days: float = 1.0
    second_interval_days: float = 3.0
    min_interval_days: float = 0.25          # 6 hours: a just-failed word comes back the same day
    fail_shrink: float = 0.5
    max_interval_days: float = 365.0
    mastery_successes: int = 4               # consecutive successes needed...
    mastery_interval_days: float = 14.0      # ...AND the interval must have grown at least this long

    @classmethod
    def from_settings(cls, values: dict) -> "SrsParams":
        known = {k: v for k, v in (values or {}).items() if k in cls.__dataclass_fields__}
        return cls(**known)


@dataclass(frozen=True)
class SrsState:
    ease: float = 2.5
    interval_days: float = 0.0
    consecutive_successes: int = 0
    successes: int = 0
    failures: int = 0
    last_review_at: datetime | None = None
    next_due_at: datetime | None = None
    status: str = "learning"                 # learning | mastered

    @property
    def retention_score(self) -> float:
        total = self.successes + self.failures
        return round(self.successes / total, 3) if total else 0.0


def initial_state(now: datetime, params: SrsParams = SrsParams()) -> SrsState:
    """State at first exposure: due for its first review after the first interval."""
    return SrsState(ease=params.ease_start, interval_days=params.first_interval_days,
                    next_due_at=now + timedelta(days=params.first_interval_days))


def apply_review(state: SrsState, correct: bool, now: datetime, params: SrsParams = SrsParams()) -> SrsState:
    if correct:
        n = state.consecutive_successes + 1
        if n == 1:
            interval = params.first_interval_days
        elif n == 2:
            interval = params.second_interval_days
        else:
            interval = max(state.interval_days, params.second_interval_days) * state.ease
        interval = min(interval, params.max_interval_days)
        ease = state.ease + params.ease_success_bonus
        successes, failures = state.successes + 1, state.failures
    else:
        n = 0
        interval = max(params.min_interval_days, state.interval_days * params.fail_shrink)
        ease = max(params.ease_min, state.ease - params.ease_fail_penalty)
        successes, failures = state.successes, state.failures + 1
    mastered = n >= params.mastery_successes and interval >= params.mastery_interval_days
    return replace(state, ease=round(ease, 4), interval_days=round(interval, 4), consecutive_successes=n,
                   successes=successes, failures=failures, last_review_at=now,
                   next_due_at=now + timedelta(days=interval), status="mastered" if mastered else "learning")


def is_due(state: SrsState, now: datetime) -> bool:
    return state.next_due_at is not None and state.next_due_at <= now
