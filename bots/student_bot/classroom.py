"""Phase 4: messages written in a group the bot has joined.

The learner middleware ignores everything that is not a private chat, so a group message never reaches the learning handlers; this is the
one place a group message is looked at. It does two things and keeps nothing else:

  1. adds the mistakes it finds to the group's anonymised mistake log (category, anonymised example, count: no text, no sender), and
  2. sends the sender ONE private correction, but only if they have started the bot and are under their daily cap.

It runs only on messages Telegram delivers to the bot, from the time the bot joined; nothing earlier is read. A failure here is logged and
swallowed: a broken analysis must never make Telegram retry the update or stop the class.
"""
from __future__ import annotations

import asyncio

from aiogram.types import Message

from app.cm import class_store, group_rules
from app.core.logging import get_logger

log = get_logger("cm_classroom")


async def handle_group_message(message: Message, sender) -> None:
    user, chat = message.from_user, message.chat
    if user is None or user.is_bot or chat.type not in group_rules.GROUP_TYPES or not message.text:
        return
    if getattr(message, "forward_origin", None) is not None or getattr(message, "via_bot", None) is not None:
        return                                                            # not the sender's own words
    msg = class_store.GroupMessage(chat.id, chat.type, user.id, message.text, (user.first_name or "", user.last_name or "", user.username or ""))
    try:
        feedback = await asyncio.to_thread(class_store.handle_group_message_sync, msg)
        if feedback:
            await sender.send_text(user.id, feedback, escape=False)       # a private chat: the user's ID is the chat ID
    except Exception:  # noqa: BLE001
        log.warning("group_message_analysis_failed", exc_info=True)       # no message text in the log
