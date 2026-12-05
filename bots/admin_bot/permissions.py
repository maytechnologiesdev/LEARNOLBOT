"""Which permission an admin-bot update needs. Pure (no aiogram). The middleware enforces it on EVERY update and callback.

ANY_ADMIN ('') means "any active administrator" (menu, help, confirmation buttons, plain-text replies in a flow). Every
action behind such an entry re-checks its own permission when it runs, and the service underneath checks it again.
The commands a learner also has (/start /help /word /settings ...) are NOT in this table: they are never administration.
Anything this table does not know needs 'admin.manage' (Super Admin only): unknown means closed.
"""
from __future__ import annotations

ANY_ADMIN = ""
UNKNOWN = "admin.manage"

COMMAND_PERMISSIONS: dict[str, str] = {
    "admin": ANY_ADMIN, "cancel": ANY_ADMIN,        # one bot: /start and /help belong to the learner side for everybody
    # vocabulary (N3)
    "vocab": "content.review", "review": "content.review", "generate": "content.review", "jobs": "content.review",
    "inventory": "content.review", "publish": "content.review", "edit": "content.review", "import": "content.review",
    # billing lists (N5) and actions (N6)
    "pending": "users.read", "subscriptions": "users.read", "codes": "users.read", "locked": "users.read",
    "verify": "payments.verify",
    # N6
    "stats": "analytics.read", "users": "users.read", "broadcast": "notifications.send", "broadcasts": "notifications.send",
    "system": "settings.read", "set": "settings.write", "logs": "audit.read",
    "incidents": "incidents.read", "errors": "incidents.read", "error": "incidents.read",
}

# callback prefix -> permission, or {action letter: permission} when actions differ
CALLBACK_PERMISSIONS: dict[str, str | dict[str, str]] = {
    "rv": "content.review", "lk": "codes.issue", "cf": ANY_ADMIN, "ad": ANY_ADMIN,
    "pv": "payments.verify", "pc": "payments.verify", "ci": "codes.issue",
    "us": {"v": "users.read", "*": "users.manage"},
    "bc": "notifications.send", "bx": "notifications.send",
    "sy": {"m": "settings.write", "*": "settings.read"},
    "in": {"o": "incidents.read", "*": "incidents.manage"},
}


def required_permission(text: str | None, callback_data: str | None) -> str:
    if callback_data:
        parts = callback_data.split(":")
        rule = CALLBACK_PERMISSIONS.get(parts[0], UNKNOWN)
        if isinstance(rule, dict):
            return rule.get(parts[1] if len(parts) > 1 else "", rule["*"])
        return rule
    body = (text or "").strip()
    if body.startswith("/"):
        command = body.split(maxsplit=1)[0][1:].split("@", 1)[0].lower()
        return COMMAND_PERMISSIONS.get(command, UNKNOWN)
    return ANY_ADMIN                                       # plain text: only meaningful inside a flow, which re-checks
