"""/channel: admin commands for the channel module, inside the student bot.

Admins are recognised by Telegram ID (cm admin list, SUPER_ADMIN_TELEGRAM_ID). The filter answers False for everyone else, so
a learner who types /channel sees exactly what they would see for any unknown command. The command is not in the public
command menu. Thin by design: parse and do in app/cm/channel_admin.py.
"""
from __future__ import annotations

import asyncio

from aiogram import Router
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.types import Message

from app.cm import channel_admin

channel_admin_router = Router(name="channel_admin")


class IsChannelAdmin(BaseFilter):
    async def __call__(self, message: Message) -> bool:
        user = message.from_user
        return bool(user) and message.chat.type == "private" and await asyncio.to_thread(channel_admin.role_of, user.id) is not None


@channel_admin_router.message(Command("channel"), IsChannelAdmin())
async def cmd_channel(message: Message, command: CommandObject, sender):
    try:
        reply = await asyncio.to_thread(channel_admin.run, message.from_user.id, command.args)
    except LookupError:
        return
    await sender.send_text(message.from_user.id, reply, escape=False)
