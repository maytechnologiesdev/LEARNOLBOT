"""Stateless placement flow: progress lives in the KV store (Redis), keyed by Telegram user ID (A3).

No Telegram, no database here. The caller persists the PlacementResult (LevelService) and then calls clear().
"""
from __future__ import annotations

import json
import secrets
from dataclasses import dataclass

from app.core.errors import ValidationFailure
from app.core.kv import KeyValueStore
from app.learning_engine.placement import (NOT_SURE, QUESTION_COUNT, PlacementResult, PlacementState, advance,
                                           compute_result, question_by_id, record_answer)
from app.learning_engine.placement_bank import BANK, PlacementQuestion

SESSION_TTL_SECONDS = 60 * 60   # an abandoned placement is forgotten after an hour

EXPIRED_MESSAGE = "That placement session has expired. Send /start to begin again."
STALE_MESSAGE = "That button is out of date. Please use the latest question."


@dataclass(frozen=True)
class PlacementPrompt:
    number: int                      # 1-based
    total: int
    question: str
    options: tuple[str, ...]         # in DISPLAY order


@dataclass(frozen=True)
class PlacementStep:
    prompt: PlacementPrompt | None = None
    result: PlacementResult | None = None

    @property
    def finished(self) -> bool:
        return self.result is not None


def _key(telegram_id: int) -> str:
    return f"placement:{telegram_id}"


class PlacementFlow:
    def __init__(self, kv: KeyValueStore, bank: tuple[PlacementQuestion, ...] = BANK):
        self.kv = kv
        self.bank = bank

    async def _load(self, telegram_id: int) -> PlacementState | None:
        raw = await self.kv.get(_key(telegram_id))
        return PlacementState.from_dict(json.loads(raw)) if raw else None

    async def _save(self, telegram_id: int, state: PlacementState) -> None:
        await self.kv.set(_key(telegram_id), json.dumps(state.to_dict()), ex=SESSION_TTL_SECONDS)

    def _prompt(self, state: PlacementState) -> PlacementPrompt:
        q = question_by_id(state.current_qid, self.bank)
        return PlacementPrompt(number=len(state.answers) + 1, total=QUESTION_COUNT, question=q.prompt,
                               options=tuple(q.options[i] for i in state.current_order))

    async def start(self, telegram_id: int) -> PlacementPrompt:
        """Begin a placement, or resume the one in progress (calling /start twice is harmless)."""
        state = await self._load(telegram_id)
        if state is None or state.current_qid is None:
            state = PlacementState(seed=secrets.randbits(32))
            advance(state, self.bank)
            await self._save(telegram_id, state)
        return self._prompt(state)

    async def answer(self, telegram_id: int, number: int, choice: int) -> PlacementStep:
        """Apply an answer to question `number` (1-based, taken from the button). `choice` is a displayed
        position, or NOT_SURE. A repeated tap on an already-answered question just re-shows the current one."""
        state = await self._load(telegram_id)
        if state is None or state.current_qid is None:
            raise ValidationFailure(EXPIRED_MESSAGE)
        expected = len(state.answers) + 1
        if number < expected:
            return PlacementStep(prompt=self._prompt(state))        # double tap / old button: idempotent
        if number > expected:
            raise ValidationFailure(STALE_MESSAGE)
        try:
            record_answer(state, choice, self.bank)
        except ValueError:
            raise ValidationFailure(STALE_MESSAGE) from None
        if advance(state, self.bank) is None:
            await self._save(telegram_id, state)   # keep the finished state until the caller has stored it
            return PlacementStep(result=compute_result(state.answers))
        await self._save(telegram_id, state)
        return PlacementStep(prompt=self._prompt(state))

    async def clear(self, telegram_id: int) -> None:
        await self.kv.delete(_key(telegram_id))

    async def in_progress(self, telegram_id: int) -> bool:
        state = await self._load(telegram_id)
        return state is not None and state.current_qid is not None


__all__ = ["NOT_SURE", "PlacementFlow", "PlacementPrompt", "PlacementStep"]
