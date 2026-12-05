"""One bot, two audiences: who is an administrator and which updates are administration.

The student middleware calls `identify()` for every private update. It decides, from the numeric Telegram ID (never from the username, except for the single
owner binding in app/administration/owner.py), whether the sender is an active administrator and with which permissions. `classify()` then says whether THIS
update is administration (an admin command, an admin button, or the answer to a question an admin flow asked) or an ordinary learner update.

The admin routers carry `IsAdminUpdate`, so for a learner, or for an admin doing something a learner does, they never match: the update falls through to the
learner handlers and a learner who types /stats sees exactly what they would see for any unknown command. A refused stranger is logged, never answered.
"""
from __future__ import annotations

from dataclasses import dataclass

from aiogram import BaseMiddleware
from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message

from app.administration import owner as owner_mod
from app.administration.confirm import get_flow
from app.administration.service import load_actor
from app.core.config import get_settings
from app.core.logging import get_logger
from bots.admin_bot import templates as t
from bots.admin_bot.permissions import required_permission
from bots.admin_bot.routing import classify, command_of, is_admin_callback, is_admin_command_text  # noqa: F401  (re-exported for the middleware)
from bots.admin_bot.security import note_denied

log = get_logger("one_bot_access")


# ---------------------------------------------------------------------------------------------- identity
@dataclass
class Identity:
    owner_id: int | None
    actor: object | None             # subscriptions.rules.Actor of an active administrator, else None
    is_owner: bool
    bound_now: bool


async def identify(session, user) -> Identity:
    settings = get_settings()

    def work(s):
        configured = settings.super_admin_telegram_id
        bound = owner_mod.bound_owner_id(s)
        decision = owner_mod.decide(telegram_id=user.id, username=user.username, private=True, configured_id=configured,
                                    configured_username=settings.owner_telegram_username, bound_id=bound)
        bound_now = False
        if decision.action == "bind":
            bound_now = owner_mod.bind_owner(s, user.id, user.username)
            bound = owner_mod.bound_owner_id(s)
        if decision.why:
            log.warning("owner_username_used_by_another_account", extra={"telegram_id": user.id})
        owner_id = configured if configured is not None else bound
        actor = load_actor(s, user.id, owner_id, enforce_config=True)
        return Identity(owner_id, actor, owner_id is not None and user.id == owner_id, bound_now)

    ident = await session.run_sync(work)
    if ident.bound_now:
        await session.commit()              # the binding must survive even if the handler that follows fails
    return ident


async def admin_flow_active(kv, user_id: int) -> bool:
    return (await get_flow(kv, user_id)) is not None or bool(await kv.get(f"adm:reason:{user_id}"))


async def note_probe(kv, user_id: int, event) -> None:
    await note_denied(kv, user_id, "callback" if isinstance(event, CallbackQuery) else "message")


# ---------------------------------------------------------------------------------------------- aiogram glue
class IsAdminUpdate(BaseFilter):
    """Matches only updates the student middleware marked as administration (see StudentContextMiddleware)."""

    async def __call__(self, event, admin_update: bool = False) -> bool:
        return bool(admin_update)


class AdminPermissionMiddleware(BaseMiddleware):
    """Inner middleware of the admin routers: runs only for an update that is administration. A real administrator who lacks the permission this particular
    update needs gets a short refusal; the permission is checked on EVERY update and button press."""

    async def __call__(self, handler, event, data):
        actor = data.get("admin_actor")
        if actor is None:                                              # cannot happen (the filter requires it); fail closed all the same
            return None
        text = (event.text or event.caption) if isinstance(event, Message) else None
        need = required_permission(text, event.data if isinstance(event, CallbackQuery) else None)
        if need and not actor.can(need):
            if isinstance(event, CallbackQuery):
                await event.answer()
            await data["sender"].send_text(event.from_user.id, t.NOT_PERMITTED)
            return None
        return await handler(event, data)


def guard(*routers) -> None:
    """Make the admin routers answer administrators doing administration, and nobody else."""
    for r in routers:
        for observer in (r.message, r.callback_query):
            observer.filter(IsAdminUpdate())
            observer.middleware(AdminPermissionMiddleware())
