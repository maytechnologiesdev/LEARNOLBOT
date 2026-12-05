"""Who owns the bot: the pure rules (stdlib only, unit-tested). The database part is app/administration/owner.py, which explains the whole design."""
from __future__ import annotations

import re
from dataclasses import dataclass

_USERNAME = re.compile(r"^[a-z0-9_]{5,32}$")          # Telegram: 5 to 32 letters, digits and underscores


def normalise_username(text: str | None) -> str:
    """'@MayTech_Admin ' -> 'maytech_admin'. Anything that cannot be a Telegram username becomes '' (which never matches anyone)."""
    value = (text or "").strip().lstrip("@").lower()
    return value if _USERNAME.match(value) else ""


@dataclass(frozen=True)
class Decision:
    action: str          # owner | bind | none
    why: str = ""        # for the log when a person is refused


def decide(*, telegram_id: int, username: str | None, private: bool, configured_id: int | None, configured_username: str,
           bound_id: int | None) -> Decision:
    """Is this Telegram user the owner, should they be bound as the owner now, or neither?"""
    if configured_id is not None:                                   # the configured ID is the authority; the username is not consulted
        return Decision("owner") if telegram_id == configured_id else Decision("none")
    mine = normalise_username(username)
    named = normalise_username(configured_username)
    claims = bool(named) and mine == named
    if bound_id is not None:
        if telegram_id == bound_id:
            return Decision("owner")
        return Decision("none", "username_held_by_another_account" if claims else "")
    if claims and private:
        return Decision("bind")
    return Decision("none")
