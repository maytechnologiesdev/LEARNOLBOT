"""AI gateway for learner-facing features (L4).

NOTE: L1 (the full AI infrastructure: usage logs, budgets, multi-key failover) is not built yet. This gateway is the small
seam L1 will replace: same public surface (`check_allowed`, `record_use`, `run_json`), so callers do not change.

Guarantees: master kill-switch; per-tier daily caps; bounded retries on malformed output; learner text never logged;
failures surface as AIUnavailable (an incident is recorded by the caller with the learner's activity) so the learner
always gets a graceful fallback instead of an error.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from app.ai.caps import cap_for_tier, cap_key, day_bucket
from app.ai.prompts import SYSTEM_JSON_ONLY
from app.ai.schemas import AIOutputError
from app.core.errors import FatalError, LearnolError, UserFacingError
from app.core.kv import KeyValueStore
from app.core.logging import get_logger
from app.core.settings_service import get_system_setting
from app.gemini.base import GeneratorError

log = get_logger("ai_gateway")


class AIUnavailable(LearnolError):
    user_message = "The AI helper isn't available right now. Your progress is safe, and a practice quiz works in the meantime."
    record_incident = True


class AICapReached(UserFacingError):
    pass


class AIGateway:
    def __init__(self, kv: KeyValueStore, generator_factory: Callable[[], Any] | None = None):
        self.kv = kv
        self._factory = generator_factory

    def _generator(self):
        if self._factory is None:
            from app.gemini.provider import get_generator

            self._factory = get_generator
        try:
            return self._factory()
        except FatalError as exc:
            raise AIUnavailable("generator not configured") from exc

    async def check_allowed(self, session, user_key: str, tier: str, tz: str,
                            now: datetime | None = None) -> None:
        if not await get_system_setting(session, "ai_enabled"):
            raise AIUnavailable("AI disabled by setting")
        cap = cap_for_tier(tier, free_cap=int(await get_system_setting(session, "ai_daily_call_cap_free")),
                           pro_cap=int(await get_system_setting(session, "ai_daily_call_cap_pro")))
        used = int(await self.kv.get(cap_key(user_key, day_bucket(now or datetime.now(timezone.utc), tz))) or 0)
        if used >= cap:
            extra = "" if tier == "pro" else " Pro learners get more."
            raise AICapReached(f"You've used today's {cap} AI practice turns. They reset at midnight.{extra} "
                               "A quiz is still open to you.")

    async def record_use(self, user_key: str, tz: str, now: datetime | None = None) -> None:
        await self.kv.incr(cap_key(user_key, day_bucket(now or datetime.now(timezone.utc), tz)), ex=2 * 86400)

    async def _count(self, name: str, *, error: bool = False, quota: bool = False, slow: bool = False) -> None:
        """Phase 9: hourly counters for the Health Centre (calls, errors, quota answers, slow calls). Never allowed to disturb a call."""
        try:
            hour = int(time.time() // 3600)
            for n, on in ((name, True), ("errors", error), ("quota", quota), ("slow", slow)):
                if on:
                    await self.kv.incr(f"cm:ai:{hour}:{n}", ex=3 * 86400)
        except Exception:  # noqa: BLE001
            pass

    async def run_json(self, session, *, build_prompt: Callable[[str], str], parse: Callable[[str], Any],
                       temperature: float = 0.4) -> tuple[Any, str]:
        """Call the model, validate with `parse`, retry (bounded) on malformed output. Returns (parsed, model_id)."""
        retries = int(await get_system_setting(session, "ai_max_retries"))
        gen = self._generator()
        note = ""
        last: Exception | None = None
        for attempt in range(retries + 1):
            started = time.monotonic()
            try:
                raw = await asyncio.to_thread(gen.generate_json, system=SYSTEM_JSON_ONLY, prompt=build_prompt(note),
                                              temperature=temperature)
                await self._count("calls", slow=time.monotonic() - started > 20)
                return parse(raw), getattr(gen, "model_id", "")
            except AIOutputError as exc:
                await self._count("calls", error=True)
                last = exc
                note = f"Your previous reply was rejected ({exc}). Reply again with ONLY the JSON object in the exact shape requested."
                log.warning("ai_output_rejected", extra={"attempt": attempt + 1, "reason": str(exc)})
            except GeneratorError as exc:
                await self._count("calls", error=True, quota="HTTP 429" in str(exc) or "rate limited" in str(exc), slow=time.monotonic() - started > 20)
                last = exc
                log.warning("ai_call_failed", extra={"attempt": attempt + 1, "retryable": exc.retryable})
                if not exc.retryable:
                    break
        raise AIUnavailable(f"AI call failed after {retries + 1} attempts: {type(last).__name__}") from last
