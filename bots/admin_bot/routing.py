"""Which updates are administration. Pure (no aiogram): unit-tested. Used by bots/student_bot/admin_access.py.

One bot serves learners and administrators, so an update is administration only when its sender is an administrator AND it is an admin command, an admin
button or the answer to a question an admin flow asked. Commands a learner also has (/start /help /word /settings ...) are never in the admin table.
"""
from __future__ import annotations

from bots.admin_bot.permissions import CALLBACK_PERMISSIONS, COMMAND_PERMISSIONS


def command_of(text: str | None) -> str:
    body = (text or "").strip()
    if body.startswith("/") and len(body) > 1:
        return body.split(maxsplit=1)[0][1:].split("@", 1)[0].lower()
    return ""


def classify(text: str | None, callback_data: str | None, flow_active: bool) -> bool:
    """True when the update is administration. Only meaningful for someone who IS an administrator."""
    if callback_data:
        return callback_data.split(":")[0] in CALLBACK_PERMISSIONS
    command = command_of(text)
    if command:
        return command in COMMAND_PERMISSIONS
    return flow_active                      # plain text is administration only while an admin flow is waiting for it


def is_admin_callback(callback_data: str | None) -> bool:
    return bool(callback_data) and callback_data.split(":")[0] in CALLBACK_PERMISSIONS


def is_admin_command_text(text: str | None) -> bool:
    """A learner typing one of these is probing the admin commands (logged, not answered)."""
    return command_of(text) in COMMAND_PERMISSIONS


