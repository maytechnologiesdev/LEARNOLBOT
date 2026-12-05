"""Admin bot billing handlers: lists, the code-limit RESET button, and (N6) action buttons on /pending. Verify, issue,
reissue and cancel run through the confirmation card in ops_handlers / ops_actions; the website can still do the same."""
from __future__ import annotations

import uuid

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.activation.service import ActivationService
from app.admin_web import queries
from app.core.errors import ValidationFailure
from app.core.queue import get_queue
from bots.admin_bot import billing_templates as bt

billing_router = Router(name="admin_billing")


def lockout_keyboard(lockout_id: str) -> InlineKeyboardMarkup:
    data = f"lk:r:{lockout_id}"                       # 'lk:r:' + 36-char UUID = 42 bytes, under Telegram's 64
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Reset limit", callback_data=data)]])


def pending_keyboard(rows, actor) -> InlineKeyboardMarkup | None:
    """One row of buttons per open request: what can be done next, limited to what THIS admin may do."""
    out = []
    for req, _pay in rows[:8]:
        buttons = []
        if req.status == "pending" and actor.can("payments.verify"):
            buttons += [(f"Verify {req.reference[-6:]}", f"pv:h:{req.id}"), ("Cancel", f"pc:c:{req.id}")]
        elif req.status in ("verified", "code_issued") and actor.can("codes.issue"):
            buttons.append((("Reissue code " if req.status == "code_issued" else "Issue code ") + req.reference[-6:], f"ci:i:{req.id}"))
        if buttons:
            out.append([InlineKeyboardButton(text=a, callback_data=b) for a, b in buttons])
    return InlineKeyboardMarkup(inline_keyboard=out) if out else None


async def send_pending(uid, sender, session, actor):
    rows = await session.run_sync(queries.open_requests)
    await sender.send_text(uid, bt.pending_list(rows), escape=False, reply_markup=pending_keyboard(rows, actor))


@billing_router.message(Command("pending"))
async def cmd_pending(message: Message, sender, session, admin_actor):
    await send_pending(message.from_user.id, sender, session, admin_actor)


@billing_router.message(Command("subscriptions"))
async def cmd_subscriptions(message: Message, sender, session):
    rows = await session.run_sync(queries.subscriptions_list)
    await sender.send_text(message.from_user.id, bt.subscriptions_list(rows), escape=False)


@billing_router.message(Command("codes"))
async def cmd_codes(message: Message, sender, session):
    rows = await session.run_sync(queries.codes_list)
    await sender.send_text(message.from_user.id, bt.codes_list(rows), escape=False)


@billing_router.message(Command("locked"))
async def cmd_locked(message: Message, sender, session):
    active, _ = await session.run_sync(queries.lockouts)
    await sender.send_text(message.from_user.id, bt.locked_list(active), escape=False)


@billing_router.callback_query(F.data.startswith("lk:r:"))
async def on_reset(call: CallbackQuery, sender, session, admin_actor):
    await call.answer()
    try:
        lockout_id = uuid.UUID(call.data.split(":", 2)[2])
    except ValueError:
        return
    try:
        row = await session.run_sync(lambda s: ActivationService(s).reset_lockout(admin_actor, lockout_id))
    except ValidationFailure:
        return await sender.send_text(call.from_user.id, bt.RESET_GONE, escape=False)
    get_queue().enqueue("billing.notify_learner", {"telegram_id": row.telegram_id, "kind": "reset"}, idempotency_key=f"reset:{lockout_id}")
    await sender.send_text(call.from_user.id, bt.RESET_OK, escape=False)
