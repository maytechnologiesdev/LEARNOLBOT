"""Async wrappers the webhook calls. The durable record is a SECOND line of defence behind the cache check, so a
database problem here fails OPEN (the update is processed, a warning is logged) and never blocks Telegram."""
from __future__ import annotations

import asyncio

from app.core.logging import get_logger

log = get_logger("cm_updates")


def _run(fn_name: str, bot: str, update_id: int):
    from app.cm import store
    from app.database.session import sync_session

    with sync_session() as session:
        return getattr(store, fn_name)(session, bot, update_id)


async def durable_claim(bot: str, update_id: int) -> bool:
    try:
        return bool(await asyncio.to_thread(_run, "claim_update", bot, update_id))
    except Exception:  # noqa: BLE001
        log.warning("durable_claim_failed", exc_info=True)
        return True


async def durable_complete(bot: str, update_id: int) -> None:
    try:
        await asyncio.to_thread(_run, "complete_update", bot, update_id)
    except Exception:  # noqa: BLE001
        log.warning("durable_complete_failed", exc_info=True)


async def durable_release(bot: str, update_id: int) -> None:
    try:
        await asyncio.to_thread(_run, "release_update", bot, update_id)
    except Exception:  # noqa: BLE001
        log.warning("durable_release_failed", exc_info=True)
