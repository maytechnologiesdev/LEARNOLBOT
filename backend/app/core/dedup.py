"""update_id deduplication (A2). Two-phase so a crash mid-processing does not lose the update.

claim()    SET NX with a SHORT ttl ("processing")  -> False means another delivery owns/finished it
complete() extends the key to the full ttl ("done") -> Telegram retries are ignored for a day
release()  deletes the key when processing failed    -> Telegram's retry is processed normally
A hard process crash simply lets the short "processing" key expire, so the retry is accepted.
"""
from __future__ import annotations

from app.core.kv import KeyValueStore

PROCESSING_TTL_SECONDS = 60


class UpdateDeduplicator:
    def __init__(self, kv: KeyValueStore, bot: str, done_ttl_seconds: int = 24 * 3600):
        self.kv = kv
        self.bot = bot
        self.done_ttl = done_ttl_seconds

    def _key(self, update_id: int) -> str:
        return f"tg:upd:{self.bot}:{update_id}"

    async def claim(self, update_id: int) -> bool:
        return await self.kv.set(self._key(update_id), "processing", ex=PROCESSING_TTL_SECONDS, nx=True)

    async def complete(self, update_id: int) -> None:
        await self.kv.set(self._key(update_id), "done", ex=self.done_ttl)

    async def release(self, update_id: int) -> None:
        await self.kv.delete(self._key(update_id))
