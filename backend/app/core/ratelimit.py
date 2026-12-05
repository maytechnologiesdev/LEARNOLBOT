"""Outbound Telegram rate limiting shared by every process through the KV store (A10).

Telegram allows roughly 30 messages/second for the whole bot and about 1 message/second per chat.
Fixed one-second windows are used: simple, shared across processes, and slightly conservative
(blocked callers also spend a slot). Telegram's own 429 + retry_after is still honoured by the sender.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from app.core.errors import RetryableError
from app.core.kv import KeyValueStore


class SendRateLimiter:
    def __init__(self, kv: KeyValueStore, *, global_per_second: int = 25, chat_per_second: int = 1,
                 max_wait_seconds: float = 10.0, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self.kv = kv
        self.global_per_second = global_per_second
        self.chat_per_second = chat_per_second
        self.max_wait_seconds = max_wait_seconds
        self._clock = clock
        self._sleep = sleep

    async def acquire(self, chat_id: int) -> None:
        waited = 0.0
        while True:
            now = self._clock()
            second = int(now)
            global_count = await self.kv.incr(f"rl:g:{second}", ex=3)
            chat_count = await self.kv.incr(f"rl:c:{chat_id}:{second}", ex=3)
            if global_count <= self.global_per_second and chat_count <= self.chat_per_second:
                return
            delay = (second + 1 - now) + 0.01
            if waited + delay > self.max_wait_seconds:
                raise RetryableError("outbound send rate limit: waited too long")
            await self._sleep(delay)
            waited += delay
