"""Builds the context dict handed to IncidentService.record(...) so every audited error carries the same facts.

Pure, stdlib only. Everything in the result is redacted again by IncidentService before storage.
"""
from __future__ import annotations

from app.core.activity import describe_update, get_activity


def bot_error_context(*, service: str, telegram_id: int | None, text: str | None = None, callback_data: str | None = None,
                      update_kind: str = "update", user_message: str = "", learner_level: int | None = None,
                      category: str = "handler") -> dict:
    activity = get_activity() or describe_update(text, callback_data)
    ctx = {"service": service, "category": category, "telegram_id": telegram_id, "activity": activity,
           "update_kind": update_kind, "user_message": user_message}
    if learner_level is not None:
        ctx["learner_level"] = learner_level
    return ctx


def api_error_context(*, method: str, path: str, user_message: str = "") -> dict:
    return {"service": "api", "category": "http", "method": method, "path": path,
            "activity": f"{method} {path}", "update_kind": "http", "user_message": user_message}
