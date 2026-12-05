"""Shared helpers for the N6 admin handlers: keyboards and the confirmation card."""
from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.administration.confirm import create_confirmation
from bots.admin_bot import callbacks as cb


def kb(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=a, callback_data=b) for a, b in r] for r in rows])


async def ask_confirm(sender, kv, admin_id: int, action: str, data: dict, summary_html: str) -> None:
    """Every sensitive action passes through here: a card with Confirm / Cancel; nothing happens until Confirm."""
    token = await create_confirmation(kv, admin_id, action, data)
    await sender.send_text(admin_id, summary_html + "\n\n<b>Confirm?</b>", escape=False,
                           reply_markup=kb([[("✅ Confirm", cb.build("cf", "y", token)), ("✖ Cancel", cb.build("cf", "n", token))]]))
