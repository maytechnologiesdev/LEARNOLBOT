"""Student bot: /upgrade and /activate (N5). Thin by design (A1): parse -> service -> format.

Expected activation failures are RETURNED by the service as a plain outcome, so the failed-attempt record commits with
the update. Whatever the outcome, the learner's message containing the code is deleted where Telegram allows."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from app.activation.service import ActivationService
from app.core.activity import set_activity
from app.core.errors import ValidationFailure
from app.payments.service import PaymentService
from app.users.dto import LearnerContext
from bots.student_bot import templates as t
from bots.student_bot import upgrade_templates as ut
from bots.student_bot.context import StudentServices
from bots.student_bot.handlers import _show

upgrade_router = Router(name="student_upgrade")


def _registered(learner: LearnerContext | None) -> LearnerContext:
    if learner is None:
        raise ValidationFailure(t.NEED_START)
    return learner


async def _upgrade(event, sender, svc: StudentServices, learner: LearnerContext | None) -> None:
    learner = _registered(learner)
    set_activity("asking to upgrade to Pro")
    view = await svc.session.run_sync(lambda s: PaymentService(s).upgrade_view(learner.telegram_id))
    await _show(event, sender, ut.upgrade_text(view.reference, view.amount_kobo, view.months, view.instructions,
                                               svc.settings.payment_contact_url, view.pro_until))


@upgrade_router.message(Command("upgrade"))
async def cmd_upgrade(message: Message, sender, svc: StudentServices, learner: LearnerContext | None):
    await _upgrade(message, sender, svc, learner)


@upgrade_router.callback_query(F.data == "up:go")
async def on_upgrade(call: CallbackQuery, sender, svc: StudentServices, learner: LearnerContext | None):
    await _upgrade(call, sender, svc, learner)


@upgrade_router.message(Command("activate"))
async def cmd_activate(message: Message, sender, svc: StudentServices, learner: LearnerContext | None):
    learner = _registered(learner)
    set_activity("activating a code")
    raw = (message.text or "").partition(" ")[2].strip()
    if not raw:
        return await _show(message, sender, ut.ACTIVATE_USAGE)
    try:                                           # keep the code out of the chat history
        await message.delete()
    except Exception:  # noqa: BLE001  Telegram may refuse (old message, no rights): never a failure
        pass
    result = await svc.session.run_sync(lambda s, code=raw: ActivationService(s).activate(learner.telegram_id, code))
    del raw
    if result.outcome == "ok":
        text = ut.activated(result.expires_at)
    elif result.outcome == "locked":
        text = ut.locked(svc.settings.payment_contact_url)
    else:
        text = ut.ACTIVATE_FAILED
    await sender.send_text(learner.telegram_id, text, escape=False)
