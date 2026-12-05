"""The learner's side of Phase 8: /report (the last 30 days, worked out now) and /deletemydata (delete my learning data from the groups, after a confirmation).

The decisions are in backend/app/cm/report_flow.py (ondemand) and retention_flow.py (request_deletion); the SQL is in report_store.py. The SQL runs in a thread so a slow query never
stalls the bot. Both commands answer only in the private chat: a report or a deletion is never shown or confirmed in a group. The scheduled weekly and monthly reports are sent by the worker.
"""
from __future__ import annotations

import asyncio

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.cm import report_rules as RR
from app.cm import report_store
from app.core.logging import get_logger
from app.users.dto import LearnerContext  # noqa: F401  (the middleware injects `learner`)

log = get_logger("report_handlers")
report_router = Router(name="reports")


def _private(message: Message) -> bool:
    return message.chat.type == "private"


def _confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=label, callback_data=data)] for label, data in RR.delete_keyboard_data()])


@report_router.message(Command("report"), _private)
async def on_report(message: Message, sender):
    text = await asyncio.to_thread(report_store.ondemand_sync, message.from_user.id)
    await sender.send_text(message.chat.id, text, escape=False)


@report_router.message(Command("deletemydata"), _private)
async def on_delete_ask(message: Message, sender):
    await sender.send_text(message.chat.id, RR.ASK_DELETE, reply_markup=_confirm_keyboard(), escape=False)


@report_router.callback_query(F.data.startswith(RR.DELETE_CB + ":"))
async def on_delete_button(call: CallbackQuery, sender):
    choice = RR.parse_delete_cb(call.data)
    if choice is None or call.message is None or call.message.chat.type != "private":
        return await call.answer()
    await call.answer()
    if choice == "n":
        return await sender.edit_text(call.message.chat.id, call.message.message_id, RR.DELETE_CANCELLED, reply_markup=None, escape=False)
    try:
        status = await asyncio.to_thread(report_store.request_deletion_sync, call.from_user.id)
    except Exception:  # noqa: BLE001  a database problem must not leave the learner with a spinner
        log.warning("delete_request_failed", exc_info=True)
        return await sender.edit_text(call.message.chat.id, call.message.message_id, RR.DELETE_BUSY, reply_markup=None, escape=False)
    text = RR.DELETE_PENDING if status == "pending" else "Your request has been recorded. Your learning data will be deleted within a few minutes, and I will tell you here when it is done."
    await sender.edit_text(call.message.chat.id, call.message.message_id, text, reply_markup=None, escape=False)
