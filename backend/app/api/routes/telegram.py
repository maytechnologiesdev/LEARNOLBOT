"""Telegram webhook for THE bot (A2): verify secret -> dedupe -> process -> 200. One bot serves learners, the channel, the group and the administrators.

Handlers are stateless and fast (one DB transaction, one or two Telegram calls). Anything slow must be
enqueued by the service layer, which is what keeps this route usable unchanged as a serverless function.
There is no second bot and no admin webhook any more: administrators are recognised inside this one (bots/student_bot/admin_access.py).
"""
from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, Request

from app.cm.updates_gate import durable_claim, durable_complete, durable_release
from app.core.config import get_settings
from app.core.dedup import UpdateDeduplicator
from app.core.kv import get_kv
from app.core.logging import get_logger
from app.core.security import secret_matches

router = APIRouter(prefix="/telegram", tags=["telegram"])
log = get_logger("telegram_webhook")


async def process_student_update(update: dict) -> None:
    from bots.student_bot.dispatcher import get_student_runtime   # lazy: API boots without aiogram installed

    runtime = get_student_runtime()
    await runtime.dispatcher.feed_raw_update(runtime.bot, update)


@router.post("/student/webhook")
async def student_webhook(request: Request, x_telegram_bot_api_secret_token: str | None = Header(None)):
    settings = get_settings()
    if not secret_matches(settings.telegram_student_webhook_secret, x_telegram_bot_api_secret_token):
        raise HTTPException(status_code=403, detail="forbidden")   # checked BEFORE the body is read
    try:
        update = await request.json()
        update_id = int(update["update_id"])
    except (ValueError, KeyError, TypeError):
        raise HTTPException(status_code=400, detail="bad update") from None

    dedup = UpdateDeduplicator(get_kv(), "student", settings.update_dedup_ttl_seconds)
    if not await dedup.claim(update_id):
        return {"status": "duplicate"}
    if not await durable_claim("student", update_id):     # Phase 0: the durable record survives a cache flush
        await dedup.complete(update_id)
        return {"status": "duplicate"}
    try:
        await process_student_update(update)
    except BaseException:
        await dedup.release(update_id)   # let Telegram's retry through; the global handler records the incident
        await durable_release("student", update_id)
        raise
    await dedup.complete(update_id)
    await durable_complete("student", update_id)
    return {"status": "ok"}
