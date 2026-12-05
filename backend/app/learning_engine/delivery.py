"""DeliveryService (spec N4 item 1-2): choose today's words, send them, THEN record them as seen.

Idempotent by construction: delivery_log has UNIQUE(user, date, slot); user_words has UNIQUE(user, word). A word becomes
"seen" only after Telegram confirms the send, so a failed send never burns a word.
"""
from __future__ import annotations

import random
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings_service import get_system_setting
from app.database.base import utcnow
from app.database.models import DeliveryLog, UserWord, Word
from app.learning_engine import srs
from app.learning_engine.distribution import Candidate, effective_level, level_mix, pick_words
from app.learning_engine.entitlements import content_cap, resolve_tier
from app.learning_engine.repository import get_words
from app.vocabulary.level_policy import effective_max_lengths


class DeliveryService:
    def __init__(self, session: AsyncSession, rng: random.Random | None = None):
        self.session = session
        self.rng = rng or random.Random()

    async def _candidates(self, level: int, max_len: int) -> list[Candidate]:
        rows = (await self.session.execute(
            select(Word.id, Word.level, Word.category_id).where(Word.status == "published", Word.level == level,
                                                                Word.word_length <= max_len))).all()
        return [Candidate(str(i), lv, str(c) if c else None) for i, lv, c in rows]

    async def choose_words(self, user_id: uuid.UUID, telegram_id: int, level: int, count: int,
                           next_level_eligible: bool = False) -> tuple[list[uuid.UUID], int, bool]:
        """Returns (word ids, shortage, relaxed_diversity). Never returns a word the learner has already seen."""
        tier = await resolve_tier(self.session, telegram_id)
        cap = await content_cap(self.session, tier)
        lvl = effective_level(level, cap)
        seen = {str(w) for w in await self.session.scalars(select(UserWord.word_id).where(UserWord.user_id == user_id))}
        recent = [str(c) if c else None for c in await self.session.scalars(
            select(Word.category_id).join(UserWord, UserWord.word_id == Word.id).where(UserWord.user_id == user_id)
            .order_by(UserWord.first_seen_at.desc()).limit(6))][::-1]
        share = float(await get_system_setting(self.session, "next_level_share"))
        max_run = int(await get_system_setting(self.session, "topic_max_consecutive"))
        lengths = effective_max_lengths(await get_system_setting(self.session, "vocab_level_max_length"))
        picked: list[Candidate] = []
        shortage, relaxed = 0, False
        for lv, n in sorted(level_mix(count, lvl, next_level_share=share, eligible=next_level_eligible, cap_level=cap).items()):
            r = pick_words(await self._candidates(lv, lengths.get(lv, 31)), count=n, already=seen | {c.word_id for c in picked},
                           recent_topics=recent, max_consecutive=max_run, rng=self.rng)
            picked += r.picked
            shortage += r.shortage
            relaxed = relaxed or r.relaxed_diversity
        return [uuid.UUID(c.word_id) for c in picked], shortage, relaxed

    async def reserve(self, user_id: uuid.UUID, day: date, word_ids: list[uuid.UUID], slot: str = "daily") -> DeliveryLog | None:
        """Create the pending log row. Returns None if today's delivery was already SENT (idempotent no-op).
        A failed/pending row from an earlier attempt is returned so the SAME words are retried."""
        await self.session.execute(pg_insert(DeliveryLog).values(
            user_id=user_id, delivery_date=day, slot=slot, status="pending", word_ids=[str(w) for w in word_ids],
            created_at=utcnow(), updated_at=utcnow()).on_conflict_do_nothing(constraint="uq_delivery_log_slot"))
        log = (await self.session.execute(select(DeliveryLog).where(
            DeliveryLog.user_id == user_id, DeliveryLog.delivery_date == day, DeliveryLog.slot == slot)
            .with_for_update())).scalar_one()
        return None if log.status in ("sent", "unreachable") else log

    async def confirm_sent(self, log: DeliveryLog, now: datetime | None = None) -> int:
        """Telegram confirmed the send: mark the log and create user_words rows (never duplicates)."""
        now = now or datetime.now(timezone.utc)
        state = srs.initial_state(now)
        created = 0
        for wid in log.word_ids:
            res = await self.session.execute(pg_insert(UserWord).values(
                user_id=log.user_id, word_id=uuid.UUID(wid), first_seen_at=now, next_due_at=state.next_due_at,
                ease=state.ease, interval_days=state.interval_days, status="learning",
                created_at=utcnow(), updated_at=utcnow()).on_conflict_do_nothing(constraint="uq_user_words_pair"))
            created += res.rowcount or 0
        log.status, log.sent_at, log.attempts = "sent", now, log.attempts + 1
        await self.session.flush()
        return created

    async def mark_failed(self, log: DeliveryLog, error: str, *, unreachable: bool = False) -> None:
        log.status = "unreachable" if unreachable else "failed"
        log.attempts += 1
        log.error = error[:300]
        await self.session.flush()

    async def todays_words(self, user_id: uuid.UUID, day: date, slot: str = "daily") -> list[Word]:
        log = await self.session.scalar(select(DeliveryLog).where(
            DeliveryLog.user_id == user_id, DeliveryLog.delivery_date == day, DeliveryLog.slot == slot, DeliveryLog.status == "sent"))
        if log is None:
            return []
        words = await get_words(self.session, [uuid.UUID(w) for w in log.word_ids])
        return [words[uuid.UUID(w)] for w in log.word_ids if uuid.UUID(w) in words]
