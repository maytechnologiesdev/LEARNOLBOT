"""The learner's side of the mock test and the examination (Phase 7): the deep link in the group button, the answers, the typed answers.

    group button  ->  https://t.me/<bot>?start=tst_<id>   Telegram shows a Start button once to someone who never used the bot; the tap carries the ID
    /start tst_<id>                                         the learner is registered if new, membership is checked, the attempt starts, the first question arrives
    a tapped option or a typed answer                       marked at once by its marking rule, stored, the next question arrives; the last one hands the attempt in

The decisions are in backend/app/cm/test_flow.py (tap, answer) and the SQL in test_store.py; this file only talks to Telegram. The SQL runs in a thread (the poll and
assignment handlers do the same), so a slow query never stalls the bot. Nothing here is shown in the group. This router is included BEFORE the assignment router: a timed
test in progress takes the learner's typed answer, not a take-away assignment they have left half done.
"""
from __future__ import annotations

import asyncio

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.cm import test_rules as TR
from app.cm import test_store
from app.cm.test_flow import Msg, Out
from app.core.logging import get_logger
from app.users.dto import LearnerContext  # noqa: F401  (the middleware injects `learner`)

log = get_logger("test_handlers")
test_router = Router(name="tests")

_MEMBER = {"creator", "administrator", "member", "restricted"}


def _keyboard(msg: Msg) -> InlineKeyboardMarkup | None:
    if msg.question_id is None:
        return None
    rows = [[InlineKeyboardButton(text=opt[:60], callback_data=TR.cb_answer(msg.question_id, i))] for i, opt in enumerate(msg.options)]
    if msg.skippable:
        rows.append([InlineKeyboardButton(text="Skip this question", callback_data=TR.cb_skip(msg.question_id))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _send_all(sender, chat_id: int, messages: tuple[Msg, ...]) -> str:
    """Send in order. Returns '' when every message arrived, else a short reason (the tap is then shown to admins as 'not delivered')."""
    for msg in messages:
        res = await sender.send_text(chat_id, msg.text, reply_markup=_keyboard(msg), escape=False)
        if not res.delivered:
            return "unreachable" if res.unreachable else "not delivered"
    return ""


async def _is_member(bot, chat_id: int, user_id: int) -> bool | None:
    """True/False from Telegram, or None when it could not be checked (then the learner is let through rather than shut out)."""
    try:
        m = await bot.get_chat_member(chat_id, user_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("test_membership_unchecked", error=type(exc).__name__)
        return None
    status = getattr(m.status, "value", m.status)
    return bool(status in _MEMBER and (status != "restricted" or getattr(m, "is_member", True)))


async def _test_payload(message: Message) -> dict | bool:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or parts[0].split("@")[0] != "/start":
        return False
    tid = TR.parse_start(parts[1])
    return {"test_id": tid} if tid is not None else False


@test_router.message(F.text, _test_payload)
async def on_test_link(message: Message, sender, svc, learner, test_id: int):
    user = message.from_user
    if learner is None:                                                   # first contact: the learner is created, exactly as /start does
        await svc.users.register(user.id, user.username, svc.settings.default_timezone)
        await svc.session.commit()
    await svc.kv.delete(f"sent:{user.id}")                                # a half-finished sentence prompt must not swallow the first answer
    chat_id = await asyncio.to_thread(test_store.peek_chat_id, test_id)
    member = await _is_member(sender.bot, chat_id, user.id) if chat_id is not None else None
    out: Out = await asyncio.to_thread(test_store.tap_sync, test_id, user.id, user.username, member)
    reason = await _send_all(sender, user.id, out.messages)
    if out.kind == "ok":
        await asyncio.to_thread(test_store.delivery_sync, test_id, user.id, reason)


async def _apply(sender, chat_id: int, message_id: int | None, out: Out) -> str:
    if out.edit is not None and message_id is not None:
        await sender.edit_text(chat_id, message_id, out.edit.text, reply_markup=None, escape=False)
    return await _send_all(sender, chat_id, out.messages)


@test_router.callback_query(F.data.startswith(TR.CB + ":"))
async def on_test_button(call: CallbackQuery, sender):
    parsed = TR.parse_cb(call.data)
    if parsed is None:
        return await call.answer()
    kind, question_id, index = parsed
    out: Out = await asyncio.to_thread(test_store.answer_sync, call.from_user.id, question_id=question_id, option_index=index, skip=(kind == "s"))
    if out.kind in ("stale", "none"):
        return await call.answer(out.messages[0].text if out.messages else TR.STALE_TEXT)
    await call.answer()
    await _apply(sender, call.from_user.id, call.message.message_id if call.message else None, out)


async def _awaiting_test(message: Message) -> bool:
    return bool(message.from_user and await asyncio.to_thread(test_store.awaiting_sync, message.from_user.id))


@test_router.message(F.text, ~F.text.startswith("/"), _awaiting_test)
async def on_test_text(message: Message, sender):
    out: Out = await asyncio.to_thread(test_store.answer_sync, message.from_user.id, text_=message.text)
    if out.kind == "none":
        return
    await _apply(sender, message.from_user.id, None, out)
