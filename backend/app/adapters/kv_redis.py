"""Redis implementation of the KeyValueStore interface (redis.asyncio)."""
from __future__ import annotations

from app.core.config import get_settings

# Compare-and-delete must be atomic or a slow holder could delete a lock someone else now owns.
_DEL_IF_EQUALS = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
# INCR + EXPIRE in one atomic step so a crash between them can never leave an immortal counter.
_INCR_WITH_TTL = (
    "local v = redis.call('incr', KEYS[1]) "
    "if v == 1 and tonumber(ARGV[1]) > 0 then redis.call('expire', KEYS[1], ARGV[1]) end "
    "return v"
)


class RedisKV:
    def __init__(self, url: str | None = None):
        import redis.asyncio as aioredis

        self._client = aioredis.from_url(url or get_settings().redis_url, decode_responses=True)

    async def get(self, key: str) -> str | None:
        return await self._client.get(key)

    async def set(self, key: str, value: str, *, ex: int | None = None, nx: bool = False) -> bool:
        return bool(await self._client.set(key, value, ex=ex, nx=nx or None))

    async def delete(self, key: str) -> None:
        await self._client.delete(key)

    async def incr(self, key: str, *, ex: int | None = None) -> int:
        return int(await self._client.eval(_INCR_WITH_TTL, 1, key, ex or 0))

    async def delete_if_equals(self, key: str, value: str) -> bool:
        return bool(await self._client.eval(_DEL_IF_EQUALS, 1, key, value))

    async def aclose(self) -> None:
        await self._client.aclose()
