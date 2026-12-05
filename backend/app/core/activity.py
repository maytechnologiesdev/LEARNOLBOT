"""What was the user doing when something broke? Pure, stdlib only.

describe_update() turns a Telegram command or button press into a short human label for the admin error audit.
Privacy rule: it NEVER includes free text the learner typed, ids from buttons, or anything after the command word.
"""
from __future__ import annotations

import re
from contextvars import ContextVar

_current: ContextVar[str | None] = ContextVar("activity", default=None)

_COMMANDS = {
    "start": "starting the bot / onboarding", "help": "reading help", "level": "viewing their level",
    "settings": "changing settings", "word": "opening today's words", "quiz": "taking a quiz",
    "revision": "doing revision", "progress": "viewing progress", "sentence": "practising a sentence (AI)",
    "explain": "asking for a deeper explanation (AI)", "tutor": "using the tutor (AI)",
    "review": "reviewing vocabulary (admin)", "generate": "generating vocabulary (admin)",
    "errors": "viewing the error audit (admin)", "upgrade": "asking to upgrade to Pro", "activate": "activating a code",
    "pending": "viewing pending payments (admin)", "subscriptions": "viewing subscriptions (admin)", "codes": "viewing codes (admin)",
    "locked": "viewing locked learners (admin)",
}
_CALLBACKS = {
    "pl": "starting the placement test", "pq": "answering a placement question", "m": "using the main menu",
    "s": "changing settings", "w": "turning pages of a word card", "wl": "opening a word from the list",
    "qs": "starting a quiz", "qa": "answering a quiz question", "qn": "moving to the next quiz question",
    "rv": "doing revision", "pr": "viewing progress", "sn": "choosing a word for sentence practice",
    "ex": "asking for a deeper explanation", "tu": "using the tutor", "up": "opening the upgrade screen", "lk": "resetting a code limit (admin)",
}
_CMD = re.compile(r"^/([A-Za-z_]{1,32})")


def set_activity(text: str | None) -> None:
    _current.set(text[:200] if text else None)


def get_activity() -> str | None:
    return _current.get()


def clear_activity() -> None:
    _current.set(None)


def describe_update(text: str | None, callback_data: str | None) -> str:
    if callback_data:
        prefix = callback_data.split(":", 1)[0]
        label = _CALLBACKS.get(prefix)
        return f"pressed a button: {label}" if label else "pressed a button"
    if text:
        m = _CMD.match(text.strip())
        if m:
            cmd = m.group(1).lower()
            return f"sent /{cmd}: {_COMMANDS[cmd]}" if cmd in _COMMANDS else f"sent /{cmd}"
        return "sent a text message"          # content deliberately not recorded
    return "sent a Telegram update"
