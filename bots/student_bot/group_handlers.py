"""Phase 2: the bot's own membership in a group (added, promoted, demoted, removed).

A `my_chat_member` update is about the bot itself, so there is no learner here and the learner middleware (which only wraps
messages and callbacks) is not involved. The handler is thin: it turns the update into a plain MembershipEvent and hands it
to app/cm/group_flow.py, run in a worker thread with its own Telegram connection (the flow uses synchronous SQL).
"""
from __future__ import annotations

import asyncio

from aiogram import Router
from aiogram.types import ChatMemberUpdated

from app.cm import group_rules, group_store

group_router = Router(name="group_membership")


def _status(member) -> str:
    s = getattr(member, "status", "")
    return str(getattr(s, "value", s))


@group_router.my_chat_member()
async def on_my_chat_member(event: ChatMemberUpdated) -> None:
    chat = event.chat
    if chat.type not in group_rules.GROUP_TYPES:
        return                                    # a private chat (a learner blocked the bot) or the channel: not this phase's concern
    ev = group_rules.MembershipEvent(chat_id=chat.id, chat_type=chat.type, title=chat.title or "", username=chat.username,
                                     old_status=_status(event.old_chat_member), new_status=_status(event.new_chat_member),
                                     actor_id=event.from_user.id if event.from_user else None)
    await asyncio.to_thread(group_store.handle_membership_sync, ev)
