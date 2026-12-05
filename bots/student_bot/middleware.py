"""Outer middleware for messages and callbacks: one DB transaction per update + learner gating.

Order of decisions: group messages go to the classroom analysis (Phase 4) and stop there, bots are ignored -> who is this (owner or administrator, by numeric ID;
the owner's username binds once, see app/administration/owner.py) -> for an ordinary learner update: maintenance notice -> load learner -> suspended notice ->
clear 'unreachable' (they just wrote to us) -> refresh username snapshot -> run the handler -> commit (rollback + re-raise on error so the error handler records
the incident). An administrator doing administration skips the learner gates (the owner can always reach the admin menu, even in maintenance mode).
"""
from __future__ import annotations

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message

from app.core.activity import clear_activity
from app.core.config import get_settings
from app.core.kv import get_kv
from app.core.settings_service import get_system_setting
from app.database.session import async_session_factory
from bots.student_bot import admin_access as access
from bots.student_bot import templates as t
from bots.student_bot.context import StudentServices


def _chat_of(event):
    return event.chat if isinstance(event, Message) else getattr(getattr(event, "message", None), "chat", None)


class StudentContextMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        clear_activity()                     # never inherit another update's activity label
        user = getattr(event, "from_user", None)
        chat = _chat_of(event)
        if user is not None and not user.is_bot and chat is not None and chat.type != "private":
            if isinstance(event, Message):                                  # Phase 4: a message in a group goes to the classroom analysis, never to the learner handlers
                from bots.student_bot.classroom import handle_group_message
                await handle_group_message(event, data["sender"])
            return None
        if user is None or user.is_bot:
            return None
        settings = get_settings()
        sender = data["sender"]

        async with async_session_factory()() as session:
            kv = get_kv()
            ident = await access.identify(session, user)
            if ident.bound_now:
                await sender.send_text(user.id, t.OWNER_BOUND, escape=False)
            text = (event.text or event.caption) if isinstance(event, Message) else None
            callback_data = event.data if isinstance(event, CallbackQuery) else None
            admin_update = False
            if ident.actor is not None:
                waiting = bool(text) and not access.command_of(text) and await access.admin_flow_active(kv, user.id)
                admin_update = access.classify(text, callback_data, waiting)
            elif access.is_admin_command_text(text) or access.is_admin_callback(callback_data):
                await access.note_probe(kv, user.id, event)          # a learner probing admin commands: logged (throttled), never answered, never told they exist

            svc = StudentServices(session=session, kv=kv, settings=settings)
            learner = None
            if not admin_update:
                if await get_system_setting(session, "maintenance_mode"):
                    return await self._notice(event, sender, user.id, t.MAINTENANCE)
                learner = await svc.users.load_context(user.id)
                if learner is not None:
                    if learner.is_suspended:
                        return await self._notice(event, sender, user.id, t.suspended_text(settings.support_contact),
                                                  escape=False)
                    if not learner.is_reachable:
                        await svc.users.mark_reachable(user.id)
                    if (learner.username or None) != ((user.username or "").lstrip("@")[:64] or None):
                        await svc.users.sync_username(user.id, user.username)
            data.update(session=session, svc=svc, learner=learner, telegram_user=user, kv=kv, admin_update=admin_update,
                        admin_actor=ident.actor, actor=ident.actor.id if ident.actor is not None else None)
            try:
                result = await handler(event, data)
            except BaseException:
                await session.rollback()
                raise
            await session.commit()
            return result

    @staticmethod
    async def _notice(event, sender, chat_id: int, text: str, escape: bool = True):
        if isinstance(event, CallbackQuery):
            await event.answer()
        await sender.send_text(chat_id, text, escape=escape)
        return None
