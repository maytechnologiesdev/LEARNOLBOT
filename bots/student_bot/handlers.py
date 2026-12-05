"""Student bot handlers. Thin by design (A1): parse input -> call a service -> format the reply.

All sending goes through TelegramSender (splitting, escaping, throttling, blocked-user handling).
User mistakes raise ValidationFailure; the shared error handler turns every exception into a friendly
message (and an incident for real faults), so nothing raw reaches the chat.
"""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.core.errors import ValidationFailure
from app.core.kv import kv_lock
from app.learning_engine.placement import NOT_SURE
from app.learning_engine.placement_flow import PlacementStep
from app.users.dto import LearnerContext
from app.users.validation import DELIVERY_TIME_PRESETS, TIMEZONE_CHOICES, daily_word_options
from bots.student_bot import callbacks as cb
from bots.student_bot import keyboards as kb
from bots.student_bot import templates as t
from bots.student_bot.context import StudentServices

router = Router(name="student")


def to_markup(keyboard: kb.Keyboard) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=b.text, callback_data=b.data) for b in row] for row in keyboard])


async def _show(event: Message | CallbackQuery, sender, text: str, keyboard: kb.Keyboard | None = None,
                *, escape: bool = False) -> None:
    """Edit the tapped message in place for callbacks; send a fresh message for commands."""
    markup = to_markup(keyboard) if keyboard else None
    if isinstance(event, CallbackQuery):
        await event.answer()
        if event.message is not None and hasattr(event.message, "message_id"):
            await sender.edit_text(event.from_user.id, event.message.message_id, text, reply_markup=markup, escape=escape)
            return
    await sender.send_text(event.from_user.id, text, reply_markup=markup, escape=escape)


def _ready(learner: LearnerContext | None) -> bool:
    return learner is not None


def _menu(svc: StudentServices) -> kb.Keyboard:
    return kb.main_menu(svc.show_coming_soon)


async def _show_prompt(event, sender, prompt) -> None:
    await _show(event, sender, t.placement_question(prompt), kb.placement_question(prompt.number))


# ---------------------------------------------------------------- commands
@router.message(CommandStart())
async def cmd_start(message: Message, sender, svc: StudentServices, learner: LearnerContext | None):
    if learner is None:                       # first contact: create the account, then place the learner
        await svc.users.register(message.from_user.id, message.from_user.username, svc.settings.default_timezone)
        await svc.session.commit()
        return await _show(message, sender, t.placement_intro(), kb.placement_start())
    if learner.level is None:
        if await svc.placement.in_progress(learner.telegram_id):      # resume where they stopped
            return await _show_prompt(message, sender, await svc.placement.start(learner.telegram_id))
        return await _show(message, sender, t.placement_intro(), kb.placement_start())
    await _show(message, sender, t.welcome_back(learner.level, learner.level_provisional), _menu(svc))


@router.message(Command("help"))
async def cmd_help(message: Message, sender, svc: StudentServices):
    await _show(message, sender, t.help_text(), _menu(svc))


@router.message(Command("level"))
async def cmd_level(message: Message, sender, learner: LearnerContext | None):
    if not _ready(learner):
        return await _show(message, sender, t.NOT_READY_HINT, escape=True)
    await _show(message, sender, t.level_text(learner.level, learner.level_provisional), kb.level(learner.level is not None))


@router.message(Command("settings"))
async def cmd_settings(message: Message, sender, learner: LearnerContext | None):
    if not _ready(learner):
        return await _show(message, sender, t.NOT_READY_HINT, escape=True)
    await _show_settings(message, sender, learner)


@router.message()
async def fallback(message: Message, sender, svc: StudentServices):
    await _show(message, sender, t.UNKNOWN_INPUT, _menu(svc), escape=True)


# ---------------------------------------------------------------- placement
@router.callback_query(F.data == "pl:go")
async def on_placement_start(call: CallbackQuery, sender, svc: StudentServices, learner: LearnerContext | None):
    if not _ready(learner):
        raise ValidationFailure(t.NEED_START)
    await _show_prompt(call, sender, await svc.placement.start(learner.telegram_id))


@router.callback_query(F.data.startswith("pq:"))
async def on_placement_answer(call: CallbackQuery, sender, svc: StudentServices, learner: LearnerContext | None):
    if not _ready(learner):
        raise ValidationFailure(t.NEED_START)
    parts = cb.parse(call.data)
    number = cb.parse_int(parts[1], 1, 99) if len(parts) == 3 else None
    choice = NOT_SURE if len(parts) == 3 and parts[2] == "x" else (cb.parse_int(parts[2], 0, 3) if len(parts) == 3 else None)
    if number is None or choice is None:
        raise ValidationFailure(t.PLACEMENT_EXPIRED)
    async with kv_lock(svc.kv, f"placement:{learner.telegram_id}") as acquired:
        if not acquired:                       # a double tap is still being processed
            return await call.answer()
        step: PlacementStep = await svc.placement.answer(learner.telegram_id, number, choice)
        if not step.finished:
            return await _show_prompt(call, sender, step.prompt)
        await svc.levels.record_placement(learner.user_id, step.result)
        await svc.session.commit()             # store the result BEFORE forgetting the session
        await svc.placement.clear(learner.telegram_id)
    line = t.settings_line(learner.delivery_time, learner.timezone, learner.daily_word_count, learner.reminders_enabled)
    await _show(call, sender, t.placement_result(step.result.level, line), _menu(svc))


# ---------------------------------------------------------------- menu
@router.callback_query(F.data.startswith("m:"))
async def on_menu(call: CallbackQuery, sender, svc: StudentServices, learner: LearnerContext | None):
    action = (cb.parse(call.data) + ("",))[1]
    if action == "soon":
        return await call.answer(t.SOON, show_alert=True)
    if not _ready(learner):
        raise ValidationFailure(t.NEED_START)
    if action == "menu":
        return await _show(call, sender, t.main_menu(), _menu(svc))
    if action == "level":
        return await _show(call, sender, t.level_text(learner.level, learner.level_provisional), kb.level(learner.level is not None))
    if action == "settings":
        return await _show_settings(call, sender, learner)
    if action == "help":
        return await _show(call, sender, t.help_text(), _menu(svc))
    await call.answer()


# ---------------------------------------------------------------- settings
async def _show_settings(event, sender, learner: LearnerContext) -> None:
    await _show(event, sender, t.settings_summary(learner.delivery_time, learner.timezone, learner.daily_word_count,
                                                   learner.reminders_enabled), kb.settings_menu(learner.reminders_enabled))


@router.callback_query(F.data.startswith("s:"))
async def on_settings(call: CallbackQuery, sender, svc: StudentServices, learner: LearnerContext | None):
    if not _ready(learner):
        raise ValidationFailure(t.NEED_START)
    parts = cb.parse(call.data)
    action, arg = (parts + ("", ""))[1], (parts + ("", ""))[2] if len(parts) > 2 else ""
    uid = learner.user_id
    if action == "home":
        return await _show_settings(call, sender, learner)
    if action == "t" and not arg:
        return await _show(call, sender, t.pick_delivery_time(learner.delivery_time), kb.delivery_time_picker(learner.delivery_time))
    if action == "z" and not arg:
        return await _show(call, sender, t.pick_timezone(learner.timezone), kb.timezone_picker(learner.timezone))
    if action == "n" and not arg:
        limit = await svc.prefs.daily_word_limit()
        return await _show(call, sender, t.pick_daily_words(learner.daily_word_count, limit),
                           kb.daily_words_picker(learner.daily_word_count, limit))
    if action == "t" and arg in DELIVERY_TIME_PRESETS:
        learner = _with(learner, delivery_time=await svc.prefs.set_delivery_time(uid, arg))
    elif action == "z" and (index := cb.parse_int(arg, 0, len(TIMEZONE_CHOICES) - 1)) is not None:
        learner = _with(learner, timezone=await svc.prefs.set_timezone(uid, TIMEZONE_CHOICES[index][1]))
    elif action == "n" and (count := cb.parse_int(arg, 1, max(daily_word_options(10**6, 10)))) is not None:
        learner = _with(learner, daily_word_count=await svc.prefs.set_daily_word_count(uid, count))
    elif action == "r" and arg in ("0", "1"):
        learner = _with(learner, reminders_enabled=await svc.prefs.set_reminders(uid, arg == "1"))
    else:
        return await call.answer()
    await _show_settings(call, sender, learner)


def _with(learner: LearnerContext, **changes) -> LearnerContext:
    from dataclasses import replace

    return replace(learner, **changes)
