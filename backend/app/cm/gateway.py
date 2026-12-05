"""The only door from the channel module to Telegram. Later phases add methods; tests pass a fake.

Phase 9: open_gateway() wraps this in the send pacer (pacing.py). Phase 0: set_chat_permissions. Phase 1: sending text, audio and polls to the channel, and reading the bot's own rights
and the webhook state for the preflight. Messages use parse_mode HTML (every dynamic value is escaped when it is built).
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Protocol


class ChatGateway(Protocol):
    async def set_chat_permissions(self, chat_id: int, permissions: dict) -> None: ...


class AiogramGateway:
    def __init__(self, bot):
        self.bot = bot

    # ---- Phase 0
    async def set_chat_permissions(self, chat_id: int, permissions: dict) -> None:
        from aiogram.types import ChatPermissions

        await self.bot.set_chat_permissions(chat_id, ChatPermissions(**permissions))

    async def chat_permissions(self, chat_id: int) -> dict:
        """Phase 4: the group's REAL permissions right now, as Telegram reports them. This is what a lock saves as the original."""
        chat = await self.bot.get_chat(chat_id)
        perms = getattr(chat, "permissions", None)
        return perms.model_dump(exclude_none=True) if perms is not None else {}

    # ---- Phase 1
    async def send_text(self, chat_id: int, text: str) -> int:
        msg = await self.bot.send_message(chat_id, text, parse_mode="HTML", disable_web_page_preview=True)
        return msg.message_id

    async def send_audio(self, chat_id: int, audio: str, caption: str | None) -> tuple[int, str | None]:
        """`audio` is a Telegram file ID or an https URL. Returns (message ID, the file ID Telegram now holds for it)."""
        msg = await self.bot.send_audio(chat_id, audio, caption=caption, parse_mode="HTML")
        return msg.message_id, (msg.audio.file_id if msg.audio else None)

    async def send_poll(self, chat_id: int, question: str, options: list[str], correct_option_id: int, explanation: str) -> int:
        # A channel's polls are always anonymous, so this is a quiz poll with a correct answer and an explanation.
        msg = await self.bot.send_poll(chat_id, question, options, type="quiz", is_anonymous=True,
                                       correct_option_id=correct_option_id, explanation=explanation or None)
        return msg.message_id

    async def bot_rights(self, chat_id: int):
        from app.cm.channel_flow import BotRights

        try:
            me = await self.bot.get_me()
            member = await self.bot.get_chat_member(chat_id, me.id)
        except Exception as exc:  # noqa: BLE001
            names = {c.__name__ for c in type(exc).__mro__}
            if names & {"TelegramForbiddenError", "TelegramBadRequest"}:     # kicked, chat not found, no access
                return BotRights("not_admin", str(exc)[:160])
            raise                                                           # a network problem is not an answer
        status = getattr(member, "status", "")
        if status not in ("administrator", "creator"):
            return BotRights("not_admin", f"its status is '{status}'")
        if status == "administrator" and getattr(member, "can_post_messages", True) is False:
            return BotRights("cannot_post", "the 'post messages' right is switched off")
        return BotRights("ok")

    # ---- Phase 2
    async def group_rights(self, chat_id: int):
        """The bot's own standing in a group: status, the three rights it needs, and whether it receives every message."""
        from app.cm.group_rules import GroupRights

        try:
            me = await self.bot.get_me()
            member = await self.bot.get_chat_member(chat_id, me.id)
        except Exception as exc:  # noqa: BLE001
            names = {c.__name__ for c in type(exc).__mro__}
            if names & {"TelegramForbiddenError", "TelegramBadRequest"}:      # kicked, chat gone, no access: that IS an answer
                return GroupRights("kicked", detail=str(exc)[:160])
            raise                                                           # a network problem is not an answer
        status = str(getattr(getattr(member, "status", ""), "value", getattr(member, "status", "")))
        return GroupRights(status,
                           can_restrict_members=bool(getattr(member, "can_restrict_members", False)),
                           can_delete_messages=bool(getattr(member, "can_delete_messages", False)),
                           can_pin_messages=bool(getattr(member, "can_pin_messages", False)),
                           reads_all_messages=bool(getattr(me, "can_read_all_group_messages", False)))

    # ---- Phase 3
    async def send_group_poll(self, chat_id: int, question: str, options: list[str], correct_option_id: int, explanation: str,
                              open_period: int) -> tuple[int, str]:
        """A NON-anonymous quiz poll, so every answer reaches the bot with the learner who gave it. Returns (message id, poll id).
        Plain text on purpose (no parse mode): a plan's questions are plain text."""
        msg = await self.bot.send_poll(chat_id, question, options, type="quiz", is_anonymous=False, correct_option_id=correct_option_id,
                                       explanation=explanation or None, explanation_parse_mode=None, question_parse_mode=None,
                                       open_period=open_period)
        return msg.message_id, msg.poll.id

    async def stop_poll(self, chat_id: int, message_id: int) -> None:
        await self.bot.stop_poll(chat_id, message_id)

    # ---- Phase 5
    async def send_button_message(self, chat_id: int, text: str, label: str, url: str) -> int:
        """A message with ONE link button (the take-away assignment: it opens the bot chat and carries the assignment ID)."""
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=label, url=url)]])
        msg = await self.bot.send_message(chat_id, text, parse_mode="HTML", disable_web_page_preview=True, reply_markup=markup)
        return msg.message_id

    async def webhook_info(self) -> dict:
        info = await self.bot.get_webhook_info()
        return {"url": info.url or "", "pending_update_count": info.pending_update_count,
                "allowed_updates": list(info.allowed_updates or []),
                "last_error_message": info.last_error_message,
                "last_error_date": info.last_error_date.timestamp() if info.last_error_date else None}


@asynccontextmanager
async def open_gateway():
    """A gateway on a NEW bot object that is closed afterwards. A worker runs each task in its own event loop, so a bot
    (and its HTTP session) cached from an earlier loop must never be reused here."""
    from aiogram import Bot
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode

    from app.core.config import get_settings
    from app.core.errors import FatalError

    s = get_settings()
    token = s.telegram_student_bot_token                 # one bot, one token: the student bot posts and takes the admin commands
    if not token:
        raise FatalError("TELEGRAM_STUDENT_BOT_TOKEN is not configured")
    from app.cm.pacing import PacedGateway, make_pacer

    bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        yield PacedGateway(AiogramGateway(bot), make_pacer())      # Phase 9: every send is spaced across chats, and 429s are shared by every process
    finally:
        await bot.session.close()
