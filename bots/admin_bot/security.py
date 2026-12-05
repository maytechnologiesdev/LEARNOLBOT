"""Logging of refused strangers for the admin bot. Pure (no aiogram): unit-tested with the in-memory KV."""
from __future__ import annotations

from app.core.logging import get_logger

log = get_logger("admin_bot_security")
DENIED_LOG_WINDOW = 600          # seconds


async def note_denied(kv, telegram_id: int, kind: str) -> bool:
    """Log a refused stranger, at most once per window plus every 50th attempt, so a spammer cannot flood the logs.
    Returns True when a log line was written."""
    count = await kv.incr(f"adm:deny:{telegram_id}", ex=DENIED_LOG_WINDOW)
    if count == 1 or count % 50 == 0:
        log.warning("admin_bot_access_denied", extra={"telegram_id": telegram_id, "kind": kind, "attempts_in_window": count})
        return True
    return False
