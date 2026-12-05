"""Phase 9: queueing and spacing of every send the channel module makes, across all chats.

Before this phase each flow called Telegram as fast as its job ran. At 07:00 the class, the reminder and a dozen private results could leave in
one burst, and Telegram answers a burst with 429 ("retry after N seconds"). The pacer sits between the flows and Telegram (it wraps the
gateway, see `PacedGateway` and `gateway.open_gateway`), so no flow changes:

  1. SPACING.  One send a second to any one chat, 18 a minute to any one group or channel (Telegram allows 20) and 25 a second for the whole
     bot (Telegram allows about 30). The counters live in the shared key-value store, so the worker, a second worker and the API all count
     the same sends.
  2. QUEUEING. A send that has to wait a little (up to 8 seconds) waits. One that would have to wait longer is NOT held in the worker: the
     pacer raises SendDeferred, the job engine puts the job back in the queue for that long, and the worker goes on to the next chat. A
     deferral is not a failure and does not use up one of a job's three retries (jobs.run_due).
  3. 429 FROM TELEGRAM. The wait Telegram asked for is stored as a cool-down for that chat, shared by every process, so nobody keeps hitting
     a chat that has asked us to slow down. The flows already treat 'retry_after' as "not sent": the claim is given back and the job retried.
  4. NUMBERS. Every send, wait, deferral, 429 and error is counted by the hour. The Health Centre reads them (health_sweep.py).

If the key-value store is down the pacer keeps working on a private in-memory copy (spacing then holds only inside one process) and says so
(`degraded`), so a Redis outage can never stop a class. Standard library only; `kv` is the KeyValueStore of app/core/kv.py.
"""
from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable

from app.cm import constants as C
from app.cm.send_errors import SendDeferred, classify, retry_after_of

STAT_TTL_SECONDS = 3 * 24 * 3600
#: What is counted. sent: delivered. waited: had to wait a moment before it left. deferred: held back and queued again. rate_limited: Telegram
#: answered 429. rejected: Telegram refused it (a blocked learner is normal, a removed bot is not). ambiguous: a timeout, may have arrived.
STAT_NAMES = ("sent", "waited", "deferred", "rate_limited", "rejected", "ambiguous")
PACED_METHODS = ("send_text", "send_audio", "send_poll", "send_group_poll", "send_button_message")


def is_group_like(chat_id: int) -> bool:
    """Groups, supergroups and channels have negative IDs; a private chat with a learner has a positive one."""
    return chat_id < 0


class ResilientKV:
    """The shared store, with a private in-memory copy behind it. A call that fails on the shared store is answered by the copy for the rest of
    this object's life and `degraded` becomes True (the Health Centre shows it). The copy is not shared, so spacing then holds per process."""

    def __init__(self, primary, fallback, clock: Callable[[], float] = time.monotonic):
        self._primary, self._fallback = primary, fallback
        self.degraded = False
        self._clock = clock

    async def _do(self, name: str, *args, **kw):
        if not self.degraded:
            try:
                return await getattr(self._primary, name)(*args, **kw)
            except Exception:  # noqa: BLE001  any failure of the shared store: carry on with the copy, loudly
                self.degraded = True
        return await getattr(self._fallback, name)(*args, **kw)

    async def get(self, key):
        return await self._do("get", key)

    async def set(self, key, value, *, ex=None, nx=False):
        return await self._do("set", key, value, ex=ex, nx=nx)

    async def delete(self, key):
        return await self._do("delete", key)

    async def incr(self, key, *, ex=None):
        return await self._do("incr", key, ex=ex)

    async def delete_if_equals(self, key, value):
        return await self._do("delete_if_equals", key, value)


def _hour(now: float) -> int:
    return int(now // 3600)


class Pacer:
    def __init__(self, kv, *, clock: Callable[[], float] = time.time, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 global_per_second: int = C.PACE_GLOBAL_PER_SECOND, chat_per_second: int = C.PACE_CHAT_PER_SECOND,
                 group_per_minute: int = C.PACE_GROUP_PER_MINUTE, max_inline_wait: float = C.PACE_MAX_INLINE_WAIT_SECONDS):
        self.kv, self._clock, self._sleep = kv, clock, sleep
        self.global_per_second, self.chat_per_second = global_per_second, chat_per_second
        self.group_per_minute, self.max_inline_wait = group_per_minute, max_inline_wait

    @property
    def degraded(self) -> bool:
        return bool(getattr(self.kv, "degraded", False))

    # ------------------------------------------------------------ numbers
    async def stat(self, name: str) -> None:
        try:
            await self.kv.incr(f"cm:stat:{_hour(self._clock())}:{name}", ex=STAT_TTL_SECONDS)
        except Exception:  # noqa: BLE001  counting must never stop a send
            pass

    # ------------------------------------------------------------ before a send
    async def _hold(self, need: float, waited: float, reason: str) -> float:
        """Wait `need` seconds, or (when the total wait would pass the limit) refuse so the job is queued again."""
        if waited + need > self.max_inline_wait:
            await self.stat("deferred")
            raise SendDeferred(need, reason)
        await self._sleep(need)
        return need

    async def before(self, chat_id: int) -> float:
        """Returns once this send may leave; the seconds it waited. Raises SendDeferred when the wait would be too long."""
        waited = 0.0
        while True:
            now = self._clock()
            until = await self.kv.get(f"cm:pace:flood:{chat_id}")
            if until is not None and float(until) > now:
                waited += await self._hold(float(until) - now + 0.05, waited, "Telegram asked the bot to slow down in this chat")
                continue
            if is_group_like(chat_id) and self.group_per_minute:
                minute = int(now // 60)
                used = int(await self.kv.get(f"cm:pace:m:{chat_id}:{minute}") or 0)
                if used >= self.group_per_minute:
                    waited += await self._hold((minute + 1) * 60 - now + 0.05, waited, f"{self.group_per_minute} messages a minute is the most one group may be sent")
                    continue
            second = int(now)
            g = await self.kv.incr(f"cm:pace:g:{second}", ex=3)
            c = await self.kv.incr(f"cm:pace:c:{chat_id}:{second}", ex=3)
            if g > self.global_per_second or c > self.chat_per_second:
                waited += await self._hold((second + 1) - now + 0.01, waited, "spacing the sends of every chat")
                continue
            if is_group_like(chat_id) and self.group_per_minute:
                await self.kv.incr(f"cm:pace:m:{chat_id}:{int(now // 60)}", ex=130)
            if waited > 0:
                await self.stat("waited")
            return waited

    # ------------------------------------------------------------ after a send
    async def flood(self, chat_id: int, seconds: float) -> None:
        """Telegram answered 429: nobody sends to this chat for that long."""
        seconds = max(1.0, min(float(seconds), 3600.0))
        try:
            await self.kv.set(f"cm:pace:flood:{chat_id}", str(self._clock() + seconds), ex=int(math.ceil(seconds)) + 2)
        except Exception:  # noqa: BLE001
            pass
        await self.stat("rate_limited")


async def read_stats(kv, now: float | None = None, hours: int = 1) -> dict[str, int]:
    """The counters of the last `hours` hours (this hour included), summed. Missing or unreadable counters count as zero."""
    now = time.time() if now is None else now
    out = {n: 0 for n in STAT_NAMES}
    for back in range(max(1, hours)):
        for name in STAT_NAMES:
            try:
                out[name] += int(await kv.get(f"cm:stat:{_hour(now) - back}:{name}") or 0)
            except Exception:  # noqa: BLE001
                pass
    return out


class PacedGateway:
    """Wraps any gateway (the real aiogram one, or a test fake). Sends go through the pacer; every other call (rights, permissions, webhook
    info, stop poll) passes straight through but is still counted when Telegram answers 429 or refuses it."""

    def __init__(self, inner, pacer: Pacer):
        self._inner, self.pacer = inner, pacer

    def __getattr__(self, name: str):
        attr = getattr(self._inner, name)               # a missing method is still an AttributeError, as before
        if not callable(attr):
            return attr
        paced = name in PACED_METHODS

        async def call(*args, **kwargs):
            chat_id = args[0] if args and isinstance(args[0], int) else None
            if paced and chat_id is not None:
                await self.pacer.before(chat_id)
            try:
                result = await attr(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001  counted, then given back unchanged: the flows decide what it means
                how = classify(exc)
                if how == "retry_after" and not isinstance(exc, SendDeferred):
                    await self.pacer.flood(chat_id if chat_id is not None else 0, retry_after_of(exc) or 5.0)
                elif how == "rejected":
                    await self.pacer.stat("rejected")
                elif how == "ambiguous":
                    await self.pacer.stat("ambiguous")
                raise
            if paced:
                await self.pacer.stat("sent")
            return result

        return call


def make_pacer() -> Pacer:
    """The pacer the worker uses: the shared store when there is one, else a private copy."""
    from app.core.kv import InMemoryKV, get_kv

    try:
        primary = get_kv()
    except Exception:  # noqa: BLE001  no Redis configured at all
        primary = None
    fallback = InMemoryKV(clock=time.time)
    kv = ResilientKV(primary, fallback) if primary is not None else ResilientKV(fallback, InMemoryKV(clock=time.time))
    if primary is None:
        kv.degraded = True                                   # no shared store at all: spacing holds only inside this process
    return Pacer(kv)
