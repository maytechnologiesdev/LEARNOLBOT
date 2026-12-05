"""Who owns the bot.

One bot serves learners and administrators, so the bot must know who its owner is. The owner is named in .env by Telegram USERNAME
(`OWNER_TELEGRAM_USERNAME`). A username is only a label: it can be changed, released and taken by someone else. So it is used exactly once:

  * the first time a person with that username writes to the bot in a private chat, their numeric Telegram ID is bound as the owner (stored in `bot_owner`,
    audited as `admin.owner_bound`, and made Super Admin);
  * from then on ONLY the numeric ID decides, on every message and every button press. Changing the username, or someone taking the old one, changes nothing.

`SUPER_ADMIN_TELEGRAM_ID`, if it is set, is the stronger authority and wins: nobody is bound and the username is not used (existing deployments behave as before).
If the bound owner's ID differs from a person now using the owner's username, that person is refused and the attempt is logged.
A lost account is recovered from the server: `python -m bots.owner show|reset` (then the new account writes to the bot and is bound).

Pure rules first (unit-tested), then the database part.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.administration.owner_rules import Decision, decide, normalise_username  # noqa: F401  (re-exported)


# ---------------------------------------------------------------------------------------------- database


def bound_owner_id(session: Session) -> int | None:
    from app.database.models import BotOwner

    row = session.get(BotOwner, 1)
    return row.telegram_id if row else None


def resolve_owner_id(session: Session) -> int | None:
    """The one Telegram ID that is the owner right now: the configured one, else the bound one, else nobody."""
    from app.core.config import get_settings

    configured = get_settings().super_admin_telegram_id
    return configured if configured is not None else bound_owner_id(session)


def bind_owner(session: Session, telegram_id: int, username: str | None) -> bool:
    """Bind the owner once. Safe against two first messages at the same instant: exactly one insert wins. Returns True for the winner."""
    from app.administration.audit import audit
    from app.administration.service import seed_super_admin
    from app.database.models import BotOwner

    inserted = session.execute(pg_insert(BotOwner).values(id=1, telegram_id=telegram_id, username=normalise_username(username) or None)
                               .on_conflict_do_nothing(index_elements=[BotOwner.id]).returning(BotOwner.id)).first()
    if inserted is None:
        return False
    seed_super_admin(session, telegram_id)
    audit(session, "system", "admin.owner_bound", f"admin:{telegram_id}", None, {"username": normalise_username(username)})
    return True


def reset_owner(session: Session, actor: str) -> bool:
    """Forget the bound owner (the server operator's recovery tool). The old Super Admin row stops counting at once: only the resolved owner ID is trusted."""
    from app.administration.audit import audit
    from app.database.models import BotOwner

    row = session.get(BotOwner, 1)
    if row is None:
        return False
    audit(session, actor, "admin.owner_reset", f"admin:{row.telegram_id}", {"username": row.username}, None)
    session.delete(row)
    session.flush()
    return True


def describe(session: Session) -> str:
    from app.core.config import get_settings
    from app.database.models import BotOwner

    s = get_settings()
    if s.super_admin_telegram_id is not None:
        return f"owner: configured Telegram ID {s.super_admin_telegram_id} (SUPER_ADMIN_TELEGRAM_ID); the username is not used"
    row = session.scalar(select(BotOwner))
    if row:
        return f"owner: Telegram ID {row.telegram_id} (bound as @{row.username or '?'} on {row.bound_at:%Y-%m-%d %H:%M} UTC)"
    named = normalise_username(s.owner_telegram_username)
    return (f"owner: not bound yet; the first private message from @{named} binds it" if named
            else "owner: nobody. Set OWNER_TELEGRAM_USERNAME (or SUPER_ADMIN_TELEGRAM_ID)")
