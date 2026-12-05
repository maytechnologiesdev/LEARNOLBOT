"""Student bot: N4 learning loop + L4 AI-assisted learning. Thin by design (A1): parse -> service -> format.

Included BEFORE the main router so its commands win over the main router's catch-all fallback. Errors are never shown
raw: user mistakes raise ValidationFailure; AI trouble is audited (with what the learner was doing) and answered with a
friendly fallback; anything else reaches the shared error handler, which audits it and shows a generic message.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select

from app.ai.gateway import AIUnavailable
from app.core.activity import set_activity
from app.core.errors import ValidationFailure
from app.core.settings_service import get_system_setting
from app.database.models import QuizAttempt, QuizSession, UserWord, Word, WordExplanation
from app.incidents.context import bot_error_context
from app.incidents.service import IncidentService
from app.learning_engine import level_rules as lr
from app.learning_engine import srs
from app.learning_engine.clock import local_date
from app.learning_engine.entitlements import resolve_tier
from app.learning_engine.repository import get_words, to_card
from app.learning_engine.word_card import PAGES, render_page
from app.users.dto import LearnerContext
from bots.student_bot import callbacks as cb
from bots.student_bot import learning_keyboards as lk
from bots.student_bot import learning_templates as lt
from bots.student_bot import templates as t
from bots.student_bot.context import StudentServices
from bots.student_bot.handlers import _show

learning_router = Router(name="student_learning")
SENTENCE_STATE_TTL = 600


def _need(learner: LearnerContext | None) -> LearnerContext:
    if learner is None or learner.level is None:
        raise ValidationFailure(t.NOT_READY_HINT)
    return learner


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError):
        raise ValidationFailure("That button has expired. Send /start to open the menu.")


def _today(learner: LearnerContext):
    return local_date(datetime.now(timezone.utc), learner.timezone)


async def _srs_params(svc: StudentServices) -> srs.SrsParams:
    return srs.SrsParams.from_settings(await get_system_setting(svc.session, "srs_params") or {})


async def _owned_word(svc: StudentServices, learner: LearnerContext, word_id: uuid.UUID) -> Word:
    owned = await svc.session.scalar(select(UserWord.id).where(UserWord.user_id == learner.user_id, UserWord.word_id == word_id))
    word = (await get_words(svc.session, [word_id])).get(word_id) if owned else None
    if word is None:
        raise ValidationFailure("I can only show words you've already received.")
    return word


async def _recent_words(svc: StudentServices, learner: LearnerContext, n: int = 5, min_level: int = 1) -> list[Word]:
    ids = list(await svc.session.scalars(select(UserWord.word_id).where(UserWord.user_id == learner.user_id)
                                         .order_by(UserWord.first_seen_at.desc()).limit(40)))
    words = await get_words(svc.session, ids)
    return [words[i] for i in ids if i in words and words[i].level >= min_level][:n]


class _Row:      # tiny adapter: keyboards want .id and .headword
    def __init__(self, w: Word):
        self.id, self.headword = w.id, w.headword


async def _ai_fallback(event, svc: StudentServices, learner: LearnerContext, exc: AIUnavailable) -> None:
    """Audit the AI failure with the learner's activity; the caller then shows a friendly fallback."""
    ctx = bot_error_context(service="bot", telegram_id=learner.telegram_id, text=getattr(event, "text", None),
                            callback_data=getattr(event, "data", None), update_kind="callback_query" if isinstance(event, CallbackQuery) else "message",
                            user_message=exc.user_message, learner_level=learner.level, category="ai")
    await IncidentService.record_async(exc.__cause__ or exc, ctx)


# ================================================================ today's words + cards
@learning_router.message(Command("word"))
async def cmd_word(message: Message, sender, svc: StudentServices, learner: LearnerContext | None):
    await _words(message, sender, svc, _need(learner))


@learning_router.callback_query(F.data == "m:words")
async def on_words(call: CallbackQuery, sender, svc: StudentServices, learner: LearnerContext | None):
    await _words(call, sender, svc, _need(learner))


async def _words(event, sender, svc, learner) -> None:
    set_activity("opening today's words")
    words = await svc.delivery.todays_words(learner.user_id, _today(learner)) or await _recent_words(svc, learner)
    if not words:
        return await _show(event, sender, lt.NOTHING_YET, lk.word_list([]))
    await _show(event, sender, lt.words_header(len(words)), lk.word_list([_Row(w) for w in words]))


@learning_router.callback_query(F.data.startswith("w:"))
async def on_card(call: CallbackQuery, sender, svc: StudentServices, learner: LearnerContext | None):
    learner = _need(learner)
    parts = cb.parse(call.data)
    page = cb.parse_int(parts[1], 0, len(PAGES) - 1) if len(parts) == 3 else None
    if page is None:
        raise ValidationFailure("That button has expired.")
    word = await _owned_word(svc, learner, _uuid(parts[2]))
    set_activity("viewing a word card")
    await _show(call, sender, render_page(to_card(word), PAGES[page]), lk.card(word.id, page, word.level))


# ================================================================ quiz / revision / tutoring
@learning_router.message(Command("quiz"))
async def cmd_quiz(message: Message, sender, svc: StudentServices, learner: LearnerContext | None):
    await _start(message, sender, svc, _need(learner), "quiz")


@learning_router.message(Command("revision"))
async def cmd_revision(message: Message, sender, svc: StudentServices, learner: LearnerContext | None):
    await _start(message, sender, svc, _need(learner), "revision")


@learning_router.message(Command("tutor"))
async def cmd_tutor(message: Message, sender, svc: StudentServices, learner: LearnerContext | None):
    await _start(message, sender, svc, _need(learner), "tutoring")


@learning_router.callback_query(F.data.in_({"qs:q", "qs:r", "qs:t"}))
async def on_start(call: CallbackQuery, sender, svc: StudentServices, learner: LearnerContext | None):
    kind = {"qs:q": "quiz", "qs:r": "revision", "qs:t": "tutoring"}[call.data]
    await _start(call, sender, svc, _need(learner), kind)


async def _start(event, sender, svc: StudentServices, learner: LearnerContext, kind: str) -> None:
    set_activity(f"starting {kind}")
    tier = await resolve_tier(svc.session, learner.telegram_id)
    if kind == "tutoring" and tier != "pro":
        return await _show(event, sender, lt.PRO_ONLY, lk.fallback_quiz(), escape=True)
    sid = await svc.quiz.open_session(learner.user_id, kind)          # resume an unfinished session
    if sid is None:
        if kind == "revision":
            ids = await svc.quiz.due_words(learner.user_id, int(await get_system_setting(svc.session, "revision_batch_size")))
        elif kind == "tutoring":
            ids = await _weak_words(svc, learner)
        else:
            ids = await svc.quiz.quiz_words(learner.user_id, int(await get_system_setting(svc.session, "quiz_length")))
        if not ids:
            return await _show(event, sender, lt.NOTHING_DUE if kind == "revision" else lt.NOTHING_YET, lk.fallback_quiz(), escape=True)
        if kind == "quiz" and learner.level >= 4:
            await _best_effort_advanced(event, svc, learner, ids)
        if kind == "tutoring":
            await _tutor_hints(event, svc, learner, tier, ids)
        sid = await svc.quiz.start(learner.user_id, learner.level, kind, ids)
        await svc.session.commit()                                       # the session exists before we show it
    await _ask(event, sender, svc, learner, sid)


async def _weak_words(svc: StudentServices, learner: LearnerContext, n: int = 3) -> list[uuid.UUID]:
    ids = list(await svc.session.scalars(select(UserWord.word_id).where(UserWord.user_id == learner.user_id, UserWord.failures > 0)
                                         .order_by((UserWord.failures - UserWord.successes).desc()).limit(n)))
    return ids or await svc.quiz.quiz_words(learner.user_id, n)


async def _best_effort_advanced(event, svc: StudentServices, learner: LearnerContext, ids: list[uuid.UUID]) -> None:
    """Top up ONE cached AI question for an Advanced/Expert word. Failure never blocks the quiz."""
    if not await get_system_setting(svc.session, "ai_enabled"):
        return
    set_activity("quiz: preparing an advanced question (AI)")
    words = await get_words(svc.session, ids)
    for wid in ids:
        if wid in words and words[wid].level >= 4:
            try:
                await svc.assist.ensure_advanced_question(wid)
            except AIUnavailable as exc:
                await _ai_fallback(event, svc, learner, exc)
            break


async def _tutor_hints(event, svc: StudentServices, learner: LearnerContext, tier: str, ids: list[uuid.UUID]) -> None:
    set_activity("tutoring: preparing hints (AI)")
    try:
        await svc.ai.check_allowed(svc.session, str(learner.user_id), tier, learner.timezone)
        for wid in ids:
            uw = await svc.session.scalar(select(UserWord).where(UserWord.user_id == learner.user_id, UserWord.word_id == wid))
            await svc.assist.tutor_hint(word_id=wid, failures=uw.failures if uw else 0)
        await svc.ai.record_use(str(learner.user_id), learner.timezone)
    except AIUnavailable as exc:                    # tutoring still runs, just without AI hints
        await _ai_fallback(event, svc, learner, exc)


async def _ask(event, sender, svc: StudentServices, learner: LearnerContext, session_id: uuid.UUID) -> None:
    cur = await svc.quiz.current(learner.user_id, session_id)
    if cur is None:
        return await _show(event, sender, "That session is finished.", lk.after_session(), escape=True)
    hint = ""
    if cur.kind == "tutoring":
        row = await svc.session.scalar(select(WordExplanation).where(WordExplanation.word_id == cur.word_id, WordExplanation.band == "tutor"))
        hint = row.content["hint"] if row else ""
    await _show(event, sender, lt.question(cur.position, cur.total, cur.payload, hint), lk.answers(cur.attempt_id, len(cur.payload["options"])))


@learning_router.callback_query(F.data.startswith("qa:"))
async def on_answer(call: CallbackQuery, sender, svc: StudentServices, learner: LearnerContext | None):
    learner = _need(learner)
    parts = cb.parse(call.data)
    if len(parts) != 3:
        raise ValidationFailure("That button has expired. Send /quiz to start again.")
    chosen = None if parts[2] == "x" else cb.parse_int(parts[2], 0, 3)
    if chosen is None and parts[2] != "x":
        raise ValidationFailure("That answer isn't valid.")
    set_activity("answering a quiz question")
    res = await svc.quiz.answer(learner.user_id, _uuid(parts[1]), chosen, today=_today(learner), srs_params=await _srs_params(svc))
    await svc.session.commit()                         # saved BEFORE we tell the learner anything
    text = lt.feedback(res.correct, res.correct_text, res.explanation, res.duplicate)
    attempt_session = await svc.session.scalar(select(QuizAttempt.session_id).where(QuizAttempt.id == uuid.UUID(parts[1])))
    if res.finished:
        kind = await svc.session.scalar(select(QuizSession.kind).where(QuizSession.id == attempt_session))
        text += "\n\n" + lt.summary(res.correct_count, res.total, kind or "quiz", res.new_achievements, res.promoted_to)
        return await _show(call, sender, text, lk.after_session())
    await _show(call, sender, text, lk.next_question(attempt_session))


@learning_router.callback_query(F.data.startswith("qn:"))
async def on_next(call: CallbackQuery, sender, svc: StudentServices, learner: LearnerContext | None):
    learner = _need(learner)
    parts = cb.parse(call.data)
    set_activity("moving to the next quiz question")
    await _ask(call, sender, svc, learner, _uuid(parts[1] if len(parts) == 2 else ""))


# ================================================================ progress
@learning_router.message(Command("progress"))
async def cmd_progress(message: Message, sender, svc: StudentServices, learner: LearnerContext | None):
    await _progress(message, sender, svc, _need(learner))


@learning_router.callback_query(F.data == "pr")
async def on_progress(call: CallbackQuery, sender, svc: StudentServices, learner: LearnerContext | None):
    await _progress(call, sender, svc, _need(learner))


async def _progress(event, sender, svc, learner) -> None:
    set_activity("viewing progress")
    needed = max(lr.HARD_MIN_ASSESSMENTS, lr.LevelRules.from_settings(await get_system_setting(svc.session, "level_rules") or {}).min_assessments)
    p = await svc.progress.summary(learner.user_id, learner.level, needed)
    await svc.session.commit()
    await _show(event, sender, lt.progress(p, learner.level, needed), lk.after_session())


# ================================================================ L4: sentence feedback
@learning_router.message(Command("sentence"))
async def cmd_sentence(message: Message, sender, svc: StudentServices, learner: LearnerContext | None):
    learner = _need(learner)
    await svc.kv.delete(f"sent:{learner.telegram_id}")
    words = await _recent_words(svc, learner)
    if not words:
        return await _show(message, sender, lt.NO_SENTENCE_WORDS, lk.fallback_quiz(), escape=True)
    await _show(message, sender, "Which word do you want to practise?", lk.pick_words("sn", [_Row(w) for w in words]), escape=True)


@learning_router.callback_query(F.data.startswith("sn:"))
async def on_sentence_pick(call: CallbackQuery, sender, svc: StudentServices, learner: LearnerContext | None):
    learner = _need(learner)
    word = await _owned_word(svc, learner, _uuid((cb.parse(call.data) + ("",))[1]))
    await svc.kv.set(f"sent:{learner.telegram_id}", str(word.id), ex=SENTENCE_STATE_TTL)
    await _show(call, sender, lt.sentence_prompt(word.headword), [])


async def _awaiting_sentence(message: Message, svc: StudentServices) -> bool:
    return bool(message.from_user and await svc.kv.get(f"sent:{message.from_user.id}"))


@learning_router.message(F.text, ~F.text.startswith("/"), _awaiting_sentence)
async def on_sentence(message: Message, sender, svc: StudentServices, learner: LearnerContext | None):
    learner = _need(learner)
    key = f"sent:{learner.telegram_id}"
    word_id = _uuid(await svc.kv.get(key) or "")
    set_activity("sentence practice: waiting for AI feedback")
    tier = await resolve_tier(svc.session, learner.telegram_id)
    word = await _owned_word(svc, learner, word_id)
    try:
        scores = await svc.assist.evaluate_sentence(user_id=learner.user_id, user_key=str(learner.user_id), tier=tier, tz=learner.timezone,
                                                    level=learner.level, word_id=word_id, sentence=message.text)
    except AIUnavailable as exc:
        await _ai_fallback(message, svc, learner, exc)
        return await _show(message, sender, exc.user_message, lk.fallback_quiz(), escape=True)
    await svc.session.commit()
    await svc.kv.delete(key)
    await _show(message, sender, lt.sentence_scores(word.headword, scores.as_dict()), lk.word_list([_Row(word)]))


# ================================================================ L4: deeper explanation
@learning_router.message(Command("explain"))
async def cmd_explain(message: Message, sender, svc: StudentServices, learner: LearnerContext | None):
    learner = _need(learner)
    words = await _recent_words(svc, learner, min_level=4)
    if not words:
        return await _show(message, sender, "Deeper explanations are for Advanced and Expert words (Levels 4-5). "
                           "You'll see this once you receive words at those levels.", lk.fallback_quiz(), escape=True)
    await _show(message, sender, "Which word?", lk.pick_words("ex", [_Row(w) for w in words]), escape=True)


@learning_router.callback_query(F.data.startswith("ex:"))
async def on_explain(call: CallbackQuery, sender, svc: StudentServices, learner: LearnerContext | None):
    learner = _need(learner)
    word = await _owned_word(svc, learner, _uuid((cb.parse(call.data) + ("",))[1]))
    set_activity("asking for a deeper explanation (AI)")
    tier = await resolve_tier(svc.session, learner.telegram_id)
    try:
        exp = await svc.assist.explanation(user_id=learner.user_id, user_key=str(learner.user_id), tier=tier, tz=learner.timezone,
                                           word_id=word.id)
    except AIUnavailable as exc:           # fallback: the stored (non-AI) deeper page, so the learner still gets value
        await _ai_fallback(call, svc, learner, exc)
        return await _show(call, sender, render_page(to_card(word), "deeper") + "\n\n<i>The AI explanation isn't available right now.</i>",
                           lk.card(word.id, 2, word.level))
    await svc.session.commit()
    await _show(call, sender, lt.explanation(word.headword, exp.nuance, exp.contrasts), lk.card(word.id, 2, word.level))
