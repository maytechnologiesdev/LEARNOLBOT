"""Typed accessor for runtime settings stored in system_settings, with versioned history."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.administration.audit import audit
from app.core.errors import ValidationFailure
from app.database.models import SettingHistory, SystemSetting

_TYPES = {"int": int, "float": float, "bool": bool, "str": str}

#: key -> (value_type, default, description). Later phases add more keys here.
DEFAULTS: dict[str, tuple[str, Any, str]] = {
    "free_content_cap_level": ("int", 4, "Highest vocabulary level available on the Free plan"),
    "ai_daily_call_cap_pro": ("int", 20, "Max AI calls per Pro user per day"),
    "activation_code_expiry_hours": ("int", 48, "Hours before an unredeemed activation code expires"),
    # ASSUMPTION (confirm with the owner): the spec did not give the free daily word limit.
    "free_daily_word_limit": ("int", 5, "Most words per day a Free-plan learner may choose"),
    # ---- N3 vocabulary
    "vocab_level_max_length": (
        "json", {"1": 7, "2": 10, "3": 13, "4": 17, "5": 31},
        "Longest headword (letters) a learner of each level may see. Level 5 is always 31"),
    "vocab_low_stock_threshold": (
        "int", 50, "Warn when published words at a level fall below this"),
    "vocab_low_stock_topic_threshold": (
        "int", 10, "Warn when a topic at a level has fewer published words than this"),
    "vocab_generation_batch_size": (
        "int", 10, "Words requested from the model per job step (use 5 in serverless mode)"),
    "vocab_generation_max_attempts": (
        "int", 3, "Model attempts (with targeted refill) per batch before the batch gives up"),
    "vocab_fuzzy_duplicate_is_error": (
        "bool", False, "Reject (instead of flag for review) near-duplicate headwords"),
    "vocab_stuck_job_minutes": (
        "int", 15, "A running generation job idle this long is failed by the reaper"),
    "maintenance_mode": ("bool", False, "When true the student bot shows a maintenance notice"),
    # ---- N4 learning loop
    "srs_params": ("json", {}, "Overrides for spaced-repetition numbers (ease_start, mastery_successes, ...)"),
    "level_rules": ("json", {}, "Overrides for promotion rules (min_assessments, min_accuracy, ...)"),
    "level_auto_promote": ("bool", True, "Apply a promotion when the level rules say 'promote' (evidence is always stored)"),
    "next_level_share": ("float", 0.2, "Share of a daily batch drawn from the next level for eligible learners"),
    "topic_max_consecutive": ("int", 2, "Most consecutive words from one topic in a learner's deliveries"),
    "quiz_length": ("int", 5, "Questions per quiz"),
    "revision_batch_size": ("int", 8, "Most due words per revision session"),
    "delivery_batch_size": ("int", 25, "Learners processed per delivery task (keeps each task short)"),
    "delivery_max_attempts": ("int", 3, "Send attempts for one learner's daily delivery before giving up"),
    # ---- N5 subscriptions and payments (the Pro PRICE lives on the subscription_plans row, edited on the dashboard)
    "activation_max_failed_attempts": ("int", 5, "Failed /activate attempts allowed per window before the learner is locked and the admin is alerted"),
    "activation_attempt_window_minutes": ("int", 60, "Rolling window (and lock length) for failed /activate attempts"),
    "separation_of_duties": ("bool", True, "The admin who verified a payment may not issue its code (Super Admin exempt)"),
    "expiry_notice_days": ("json", [7, 3, 1], "Days before expiry when a learner is reminded"),
    "payment_instructions": ("str", "", "Optional text shown to learners under /upgrade (for example bank account details)"),
    # ---- N6 minimal administration (admin Telegram bot)
    "broadcast_batch_size": ("int", 25, "Learners messaged per broadcast task (keeps each task short; 40 is the most that is sensible)"),
    "broadcast_max_chars": ("int", 1500, "Longest announcement text an admin may broadcast"),
    "incident_alert_cooldown_minutes": ("int", 60, "A critical incident alerts the Super Admin at most once per this many minutes"),
    "incident_critical_affected_users": ("int", 5, "An incident that touched this many different learners inside the window becomes CRITICAL"),
    "incident_critical_occurrences": ("int", 20, "An incident that recurred this many times inside the window becomes CRITICAL"),
    "incident_critical_window_minutes": ("int", 60, "Look-back window for the two critical thresholds above"),
    "incident_telegram_show_traceback": ("bool", False, "Show redacted tracebacks in /error (plan N6: technical details stay out of Telegram)"),
    "admin_code_message_ttl_minutes": ("int", 15, "The admin-bot message that shows an activation code deletes itself after this many minutes"),
    # ---- L4 AI-assisted learning
    "ai_enabled": ("bool", True, "Master switch for AI features; off = non-AI fallbacks only"),
    "ai_daily_call_cap_free": ("int", 3, "Max AI calls per Free user per day (their local day)"),
    "ai_max_retries": ("int", 2, "Extra model attempts when output is malformed"),
}


def _check(value_type: str, value: Any) -> Any:
    if value_type == "json":
        json.dumps(value)
        return value
    if value_type not in _TYPES:
        raise ValidationFailure(f"Unknown setting type: {value_type}")
    expected = _TYPES[value_type]
    # bool is a subclass of int: reject True/False for int/float, and ints for bool.
    if (expected is not bool and isinstance(value, bool)) or not isinstance(value, expected):
        if not (expected is float and isinstance(value, int) and not isinstance(value, bool)):
            raise ValidationFailure(f"Setting expects {value_type}")
    return expected(value) if expected is float else value


class SettingsService:
    def __init__(self, session: Session):
        self.session = session

    def ensure_defaults(self) -> None:
        """Insert default rows for missing keys (idempotent)."""
        existing = set(self.session.scalars(select(SystemSetting.key)))
        for key, (vtype, default, desc) in DEFAULTS.items():
            if key not in existing:
                self.session.add(SystemSetting(key=key, value={"v": default}, value_type=vtype, version=1, description=desc))
        self.session.flush()

    def get(self, key: str, default: Any = None) -> Any:
        row = self.session.get(SystemSetting, key)
        if row is None:
            if default is not None:
                return default
            if key in DEFAULTS:
                return DEFAULTS[key][1]
            raise KeyError(key)
        return row.value["v"]

    def set(self, key: str, value: Any, changed_by: str) -> SystemSetting:
        row = self.session.get(SystemSetting, key)
        if row is None:
            if key not in DEFAULTS:
                raise ValidationFailure("Unknown setting.")
            self.ensure_defaults()
            row = self.session.get(SystemSetting, key)
        value = _check(row.value_type, value)
        old = row.value
        row.value = {"v": value}
        row.version += 1
        self.session.add(SettingHistory(key=key, version=row.version, old_value=old, new_value=row.value, changed_by=changed_by))
        audit(self.session, changed_by, "settings.change", key, old, row.value)
        self.session.flush()
        return row


async def get_system_setting(async_session, key: str, default: Any = None) -> Any:
    """Read one runtime setting from async code (bot/API) through the same typed accessor."""
    return await async_session.run_sync(lambda sync_session: SettingsService(sync_session).get(key, default))
