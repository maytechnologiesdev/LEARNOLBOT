"""Throttled Telegram sender (adapter layer, no business logic).

Responsibilities (spec N2 item 2): split messages under 4096 characters, HTML-escape, rate limit,
honour retry_after on HTTP 429, and treat 'bot was blocked' as a normal state (mark the learner
unreachable) instead of an incident.

aiogram is NOT imported here: errors are classified by class name so this module is testable without
the framework and survives minor aiogram refactors. `bot` only needs send_message / edit_message_text.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.core.errors import RetryableError
from app.core.logging import get_logger
from app.core.messaging import split_message
from app.core.ratelimit import SendRateLimiter

log = get_logger("telegram_sender")

#: Telegram "Bad Request" texts that mean the chat can never receive our messages.
_UNREACHABLE_BAD_REQUEST = ("chat not found", "user not found", "peer_id_invalid")


_UNREACHABLE = object()   # sentinel returned by _call when the chat can never receive messages


@dataclass(frozen=True)
class SendResult:
    delivered: bool
    unreachable: bool = False
    message_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class TelegramFailure:
    kind: str                      # retry_after | unreachable | not_modified | transient | other
    retry_after: float = 0.0


def classify_telegram_error(exc: BaseException) -> TelegramFailure:
    names = {cls.__name__ for cls in type(exc).__mro__}
    text = str(exc).lower()
    if "TelegramRetryAfter" in names:
        return TelegramFailure("retry_after", float(getattr(exc, "retry_after", 1) or 1))
    if "TelegramForbiddenError" in names:      # blocked by user, user deactivated, kicked...
        return TelegramFailure("unreachable")
    if "TelegramBadRequest" in names:
        if "message is not modified" in text:
            return TelegramFailure("not_modified")
        if any(marker in text for marker in _UNREACHABLE_BAD_REQUEST):
            return TelegramFailure("unreachable")
        return TelegramFailure("other")
    if names & {"TelegramNetworkError", "TelegramServerError"}:
        return TelegramFailure("transient")
    return TelegramFailure("other")


class TelegramSender:
    def __init__(self, bot, limiter: SendRateLimiter,
                 on_unreachable: Callable[[int], Awaitable[None]] | None = None, *,
                 max_attempts: int = 3, max_retry_after: float = 20.0,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self.bot = bot
        self.limiter = limiter
        self.on_unreachable = on_unreachable
        self.max_attempts = max_attempts
        self.max_retry_after = max_retry_after
        self._sleep = sleep

    async def send_text(self, chat_id: int, text: str, *, reply_markup=None, escape: bool = True) -> SendResult:
        """Send `text` (plain by default, escaped for HTML). Long text becomes several messages;
        the keyboard is attached to the last one. Stops at the first unreachable result."""
        chunks = split_message(text, escape=escape)
        ids: list[int] = []
        for index, chunk in enumerate(chunks):
            markup = reply_markup if index == len(chunks) - 1 else None
            outcome = await self._call(chat_id, lambda c=chunk, m=markup: self.bot.send_message(
                chat_id, c, parse_mode="HTML", reply_markup=m))
            if outcome is _UNREACHABLE:
                return SendResult(False, True, tuple(ids))
            message_id = getattr(outcome, "message_id", None)
            if message_id is not None:
                ids.append(message_id)
        return SendResult(True, False, tuple(ids))

    async def edit_text(self, chat_id: int, message_id: int, text: str, *, reply_markup=None,
                        escape: bool = True) -> SendResult:
        """Edit a message in place. Overflow beyond 4096 characters is sent as follow-up messages."""
        chunks = split_message(text, escape=escape)
        last = len(chunks) - 1
        outcome = await self._call(chat_id, lambda: self.bot.edit_message_text(
            chunks[0], chat_id=chat_id, message_id=message_id, parse_mode="HTML",
            reply_markup=reply_markup if last == 0 else None))
        if outcome is _UNREACHABLE:
            return SendResult(False, True)
        if last == 0:
            return SendResult(True, False, (message_id,))
        rest = await self.send_text(chat_id, "\n".join(chunks[1:]), reply_markup=reply_markup, escape=False)
        return SendResult(rest.delivered, rest.unreachable, (message_id, *rest.message_ids))

    async def _call(self, chat_id: int, make_call: Callable[[], Awaitable]):
        for attempt in range(1, self.max_attempts + 1):
            await self.limiter.acquire(chat_id)
            try:
                return await make_call()
            except Exception as exc:  # noqa: BLE001 - classified below; unknown errors are re-raised
                failure = classify_telegram_error(exc)
                if failure.kind == "not_modified":
                    return None
                if failure.kind == "unreachable":
                    log.info("telegram_unreachable", extra={"chat_id": chat_id})
                    if self.on_unreachable is not None:
                        await self.on_unreachable(chat_id)
                    return _UNREACHABLE
                if failure.kind == "retry_after":
                    if attempt < self.max_attempts and failure.retry_after <= self.max_retry_after:
                        log.warning("telegram_retry_after", extra={"seconds": failure.retry_after})
                        await self._sleep(failure.retry_after + 0.5)
                        continue
                    raise RetryableError("telegram rate limited") from exc
                if failure.kind == "transient":
                    if attempt < self.max_attempts:
                        await self._sleep(0.5 * attempt)
                        continue
                    raise RetryableError("telegram temporarily unavailable") from exc
                raise
        raise RetryableError("telegram send attempts exhausted")

