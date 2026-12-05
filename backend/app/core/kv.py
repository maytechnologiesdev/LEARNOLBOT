"""Short-lived key/value state (A3). Interface + in-memory implementation + lock helper.

core/ never imports redis. The Redis implementation lives in app/adapters/kv_redis.py and is loaded by
name, exactly like the queue. InMemoryKV is for tests and local experiments only: it is per-process,
so it must never be used in a deployment that runs more than one process.
"""
from __future__ import annotations

import asyncio
import importlib
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Protocol


class KeyValueStore(Protocol):
    async def get(self, key: str) -> str | None: ...

    async def set(self, key: str, value: str, *, ex: int | None = None, nx: bool = False) -> bool:
        """Store a value. With nx=True only if the key does not exist. Returns True if stored."""
        ...

    async def delete(self, key: str) -> None: ...

    async def incr(self, key: str, *, ex: int | None = None) -> int:
        """Atomically add 1 (creating the key at 1). `ex` sets a TTL when the key is created."""
        ...

    async def delete_if_equals(self, key: str, value: str) -> bool:
        """Atomic compare-and-delete (used to release locks safely)."""
        ...


class InMemoryKV:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._data: dict[str, tuple[str, float | None]] = {}
        self._clock = clock

    def _live(self, key: str) -> str | None:
        item = self._data.get(key)
        if item is None:
            return None
        value, expires = item
        if expires is not None and expires <= self._clock():
            del self._data[key]
            return None
        return value

    def _expiry(self, ex: int | None) -> float | None:
        return None if ex is None else self._clock() + ex

    async def get(self, key: str) -> str | None:
        return self._live(key)

    async def set(self, key: str, value: str, *, ex: int | None = None, nx: bool = False) -> bool:
        if nx and self._live(key) is not None:
            return False
        self._data[key] = (value, self._expiry(ex))
        return True

    async def delete(self, key: str) -> None:
        self._data.pop(key, None)

    async def incr(self, key: str, *, ex: int | None = None) -> int:
        current = self._live(key)
        if current is None:
            self._data[key] = ("1", self._expiry(ex))
            return 1
        _, expires = self._data[key]
        new = int(current) + 1
        self._data[key] = (str(new), expires)
        return new

    async def delete_if_equals(self, key: str, value: str) -> bool:
        if self._live(key) == value:
            del self._data[key]
            return True
        return False


@asynccontextmanager
async def kv_lock(kv: KeyValueStore, name: str, ttl_seconds: int = 10) -> AsyncIterator[bool]:
    """Best-effort mutual exclusion. Yields True if the lock was acquired, False if someone holds it.

    The TTL guarantees a crashed holder cannot block forever. Release only deletes our own token.
    """
    token = uuid.uuid4().hex
    key = f"lock:{name}"
    acquired = await kv.set(key, token, ex=ttl_seconds, nx=True)
    try:
        yield acquired
    finally:
        if acquired:
            await kv.delete_if_equals(key, token)


_BACKENDS = {"redis": "app.adapters.kv_redis:RedisKV"}


def _running_loop():
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def get_kv() -> KeyValueStore:
    """Store for the configured backend (Redis today).

    A Redis client is bound to the event loop it was first used in. The API process has ONE long-lived loop, so it keeps
    one client. A Celery task calls asyncio.run() every time, i.e. a NEW loop per task: reusing the old client there fails
    with 'attached to a different loop' (found in the N6 audit of N4/N5). So the cached client is remembered together with
    its loop and replaced when the running loop changes.
    """
    global _instance, _instance_loop
    if _override is not None:
        return _override
    loop = _running_loop()
    if _instance is None or _instance_loop is not loop:
        module, cls = _BACKENDS["redis"].split(":")
        _instance, _instance_loop = getattr(importlib.import_module(module), cls)(), loop
    return _instance


_instance: KeyValueStore | None = None
_instance_loop = None
_override: KeyValueStore | None = None


def set_kv_for_tests(kv: KeyValueStore | None) -> None:
    global _instance, _instance_loop, _override
    _override = kv
    _instance, _instance_loop = None, None
