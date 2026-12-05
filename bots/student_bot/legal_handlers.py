"""Student bot: /terms and /privacy (N7). Plain text, no state, available before and after registration."""
from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from bots.student_bot import legal_templates as lt
from bots.student_bot.context import StudentServices
from bots.student_bot.handlers import _show

legal_router = Router(name="student_legal")


def _contact(svc: StudentServices) -> str:
    return svc.settings.support_contact or svc.settings.payment_contact_url


@legal_router.message(Command("privacy"))
async def cmd_privacy(message: Message, sender, svc: StudentServices):
    await _show(message, sender, lt.privacy_text(_contact(svc)))


@legal_router.message(Command("terms"))
async def cmd_terms(message: Message, sender, svc: StudentServices):
    await _show(message, sender, lt.terms_text(_contact(svc)))
