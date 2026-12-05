"""N4 background tasks (server: Celery; serverless: /internal/jobs/<n>). Same functions in both modes.

Each task is short and idempotent: `learning.schedule_deliveries` runs every 15 minutes, finds learners whose local delivery
slot is now and who have no SENT delivery today, and enqueues batches of N learners. `learning.deliver_batch` sends. The
delivery_log unique key makes a re-run (double cron, retry) harmless. Telegram sending is async, so a batch runs its own
event loop; one learner failing never stops the rest.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from datetime import datetime, timezone

from app.core.logging import get_logger
from app.core.queue import get_queue
from app.core.tasks import task
from app.learning_engine.clock import in_delivery_slot, local_date, past_delivery_time

log = get_logger("learning_tasks")


def _chunks(items: list, n: int):
    for i in range(0, len(items), n):
        yield items[i:i + n]


@task("learning.schedule_deliveries")
def schedule_deliveries(payload: dict) -> None:
    from sqlalchemy import select

    from app.database.models import DeliveryLog, User, UserProfile, UserSettings
    from app.database.session import sync_session_factory
    from app.core.settings_service import SettingsService

    now = datetime.now(timezone.utc)
    with sync_session_factory()() as s:
        size = int(SettingsService(s).get("delivery_batch_size"))
        rows = s.execute(select(User.id, User.telegram_id, UserSettings.timezone, UserSettings.delivery_time)
                         .join(UserSettings, UserSettings.user_id == User.id).join(UserProfile, UserProfile.user_id == User.id)
                         .where(User.status == "active", User.is_reachable.is_(True), UserProfile.current_level.is_not(None))).all()
        due = []
        for uid, tg, tz, dtime in rows:
            if in_delivery_slot(now, tz, dtime) or past_delivery_time(now, tz, dtime):
                due.append((uid, tz))
        done = set(s.execute(select(DeliveryLog.user_id).where(DeliveryLog.status.in_(("sent", "unreachable")),
                                                               DeliveryLog.slot == "daily")
                             .where(DeliveryLog.delivery_date.in_({local_date(now, tz) for _, tz in due} or {now.date()}))).scalars())
        todo = [str(uid) for uid, tz in due if uid not in done]
    for i, batch in enumerate(_chunks(todo, size)):
        get_queue().enqueue("learning.deliver_batch", {"user_ids": batch},
                            idempotency_key=f"deliver:{now:%Y%m%d%H}{now.minute // 15}:{i}:{batch[0]}")
    log.info("deliveries_scheduled", extra={"learners": len(todo)})


@task("learning.deliver_batch")
def deliver_batch(payload: dict) -> None:
    asyncio.run(_deliver_batch([str(u) for u in payload["user_ids"]]))


async def _deliver_batch(user_ids: list[str]) -> None:
    import uuid

    from app.core.activity import set_activity
    from app.database.session import async_session_factory
    from app.incidents.context import bot_error_context
    from app.incidents.service import IncidentService
    from app.users.service import UserService
    from app.learning_engine.delivery import DeliveryService
    from app.learning_engine.repository import get_words, to_card
    from app.learning_engine.word_card import render_page
    from bots.student_bot import learning_keyboards as lk
    from bots.student_bot import learning_templates as lt
    from bots.student_bot.dispatcher import get_student_runtime
    from bots.student_bot.handlers import to_markup
    from sqlalchemy import select
    from app.database.models import User

    runtime = get_student_runtime()
    now = datetime.now(timezone.utc)
    for uid in user_ids:
        tg_id = None
        try:
            async with async_session_factory()() as session:
                user_id = uuid.UUID(uid)
                learner = await UserService(session).load_context(
                    (await session.scalar(select(User.telegram_id).where(User.id == user_id))) or 0)
                if learner is None or learner.level is None or learner.is_suspended or not learner.is_reachable:
                    continue
                tg_id = learner.telegram_id
                set_activity("scheduled daily word delivery")
                day = local_date(now, learner.timezone)
                svc = DeliveryService(session)
                existing = await svc.reserve(user_id, day, [])      # no-op if already sent today; returns a retryable row otherwise
                if existing is None:
                    continue
                ids = [uuid.UUID(w) for w in existing.word_ids]
                if not ids:
                    count = learner.daily_word_count
                    ids, shortage, relaxed = await svc.choose_words(user_id, learner.telegram_id, learner.level, count)
                    if shortage:
                        log.warning("low_inventory", extra={"level": learner.level, "shortage": shortage})
                    existing.word_ids = [str(w) for w in ids]
                if not ids:
                    await session.commit()
                    continue
                words = await get_words(session, ids)
                ordered = [words[i] for i in ids if i in words]
                intro = await runtime.sender.send_text(learner.telegram_id, lt.daily_intro(len(ordered)), escape=False)
                if intro.unreachable:
                    await svc.mark_failed(existing, "unreachable", unreachable=True)
                    await session.commit()
                    continue
                first = ordered[0]
                result = await runtime.sender.send_text(
                    learner.telegram_id, render_page(to_card(first), "core"), escape=False,
                    reply_markup=to_markup(lk.word_list([SimpleNamespace(id=w.id, headword=w.headword) for w in ordered])))
                if result.delivered:
                    await svc.confirm_sent(existing, now)
                else:
                    await svc.mark_failed(existing, "send not confirmed")
                await session.commit()
        except Exception as exc:  # noqa: BLE001  one learner failing must not stop the batch
            await IncidentService.record_async(exc, bot_error_context(
                service="worker", telegram_id=tg_id, update_kind="task", category="delivery",
                user_message="(no message shown: background delivery)"))
            log.error("delivery_failed", extra={"user_id": uid, "error_type": type(exc).__name__})


@task("learning.send_revision_reminders")
def send_revision_reminders(payload: dict) -> None:
    asyncio.run(_reminders())


async def _reminders() -> None:
    from sqlalchemy import func, select

    from app.database.models import User, UserProgress, UserSettings, UserWord
    from app.database.session import async_session_factory
    from bots.student_bot import learning_templates as lt
    from bots.student_bot.dispatcher import get_student_runtime
    from bots.student_bot.handlers import to_markup
    from bots.student_bot.keyboards import Button
    from bots.student_bot import callbacks as cb

    runtime = get_student_runtime()
    now = datetime.now(timezone.utc)
    async with async_session_factory()() as session:
        rows = (await session.execute(
            select(User.id, User.telegram_id, UserSettings.timezone, func.count(UserWord.id))
            .join(UserSettings, UserSettings.user_id == User.id).join(UserWord, UserWord.user_id == User.id)
            .where(User.status == "active", User.is_reachable.is_(True), UserSettings.reminders_enabled.is_(True),
                   UserWord.next_due_at <= now).group_by(User.id, User.telegram_id, UserSettings.timezone))).all()
        for uid, tg, tz, due in rows:
            today = local_date(now, tz)
            prog = await session.scalar(select(UserProgress).where(UserProgress.user_id == uid))
            if prog is not None and prog.last_reminder_date == today:
                continue                         # at most one reminder per learner per day
            if not (9 <= now.astimezone(ZoneInfo(tz)).hour < 20):
                continue                         # never at night
            res = await runtime.sender.send_text(tg, lt.reminder(due), escape=False,
                                                 reply_markup=to_markup([[Button("Start revision", cb.build("qs", "r"))]]))
            if res.delivered:
                if prog is None:
                    prog = UserProgress(user_id=uid)
                    session.add(prog)
                prog.last_reminder_date = today
        await session.commit()
