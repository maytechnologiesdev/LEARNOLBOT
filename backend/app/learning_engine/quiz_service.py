"""QuizService: quizzes, revision and tutoring sessions (spec N4 items 4-6).

Every answer is written (flush) before the caller commits and tells the learner it was saved. Answering the same question
twice (double tap, retry) is a no-op that returns the first result. Scoring is code (quiz_builder.score_answer).
"""
from __future__ import annotations

import random
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ValidationFailure
from app.core.settings_service import get_system_setting
from app.database.base import utcnow
from app.database.models import (LevelHistory, QuizAttempt, QuizQuestion, QuizSession, UserProfile, UserWord, Word)
from app.learning_engine import level_rules as lr
from app.learning_engine import srs
from app.learning_engine.progress_service import ProgressService
from app.learning_engine.quiz_builder import build_for_word, score_answer
from app.learning_engine.repository import get_words, to_facts

NO_WORDS = "You don't have any words to practise yet. Your first words will arrive at your delivery time."


@dataclass
class Current:
    session_id: uuid.UUID
    attempt_id: uuid.UUID
    position: int
    total: int
    kind: str
    payload: dict
    word_id: uuid.UUID


@dataclass
class AnswerResult:
    correct: bool
    duplicate: bool
    explanation: str
    correct_text: str
    finished: bool
    correct_count: int = 0
    total: int = 0
    new_achievements: list[str] = field(default_factory=list)
    promoted_to: int | None = None


class QuizService:
    def __init__(self, session: AsyncSession, rng: random.Random | None = None):
        self.session = session
        self.rng = rng or random.Random()

    # ------------------------------------------------------------ questions
    async def ensure_questions(self, words: list[Word], per_word: int = 3) -> None:
        """Build and cache code-generated questions for any word that has none yet."""
        if not words:
            return
        have = set(await self.session.scalars(select(QuizQuestion.word_id).where(
            QuizQuestion.word_id.in_([w.id for w in words]), QuizQuestion.source == "code")))
        todo = [w for w in words if w.id not in have]
        if not todo:
            return
        pool_rows = (await self.session.scalars(select(Word).where(Word.status == "published", Word.level.in_({w.level for w in todo}))
                                                .limit(60))).all()
        pool = [f for f in (to_facts(w) for w in {w.id: w for w in [*pool_rows, *todo]}.values()) if f]
        for w in todo:
            facts = to_facts(w)
            if facts is None:
                continue
            for q in build_for_word(facts, pool, self.rng, per_word):
                self.session.add(QuizQuestion(word_id=w.id, qtype=q.type, level=w.level, payload=q.to_dict(), source="code"))
        await self.session.flush()

    # ------------------------------------------------------------ choosing words
    async def quiz_words(self, user_id: uuid.UUID, n: int) -> list[uuid.UUID]:
        """Weakest-first: fewest consecutive successes, then least recently reviewed."""
        return list(await self.session.scalars(select(UserWord.word_id).where(UserWord.user_id == user_id)
                                               .order_by(UserWord.consecutive_successes, UserWord.last_review_at.asc().nullsfirst())
                                               .limit(n)))

    async def due_words(self, user_id: uuid.UUID, n: int, now: datetime | None = None) -> list[uuid.UUID]:
        now = now or datetime.now(timezone.utc)
        return list(await self.session.scalars(select(UserWord.word_id).where(UserWord.user_id == user_id, UserWord.next_due_at <= now)
                                               .order_by(UserWord.next_due_at).limit(n)))

    async def due_count(self, user_id: uuid.UUID, now: datetime | None = None) -> int:
        now = now or datetime.now(timezone.utc)
        return await self.session.scalar(select(func.count()).select_from(UserWord).where(
            UserWord.user_id == user_id, UserWord.next_due_at <= now)) or 0

    # ------------------------------------------------------------ sessions
    async def open_session(self, user_id: uuid.UUID, kind: str) -> uuid.UUID | None:
        return await self.session.scalar(select(QuizSession.id).where(
            QuizSession.user_id == user_id, QuizSession.kind == kind, QuizSession.status == "open")
            .order_by(QuizSession.started_at.desc()).limit(1))

    async def start(self, user_id: uuid.UUID, level: int, kind: str, word_ids: list[uuid.UUID]) -> uuid.UUID:
        """Resume an open session of this kind, else build a new one. Raises ValidationFailure when there is nothing to ask."""
        existing = await self.open_session(user_id, kind)
        if existing:
            return existing
        words = await get_words(self.session, word_ids)
        await self.ensure_questions(list(words.values()))
        picks: list[tuple[uuid.UUID, uuid.UUID]] = []
        used: set[str] = set()
        for wid in word_ids:
            qs = list(await self.session.scalars(select(QuizQuestion).where(QuizQuestion.word_id == wid)))
            self.rng.shuffle(qs)
            q = next((q for q in qs if q.qtype not in used), qs[0] if qs else None)
            if q is not None:
                used.add(q.qtype)
                picks.append((wid, q.id))
                if len(used) >= 6:
                    used.clear()
        if not picks:
            raise ValidationFailure(NO_WORDS)
        s = QuizSession(user_id=user_id, kind=kind, level=level, total=len(picks))
        self.session.add(s)
        await self.session.flush()
        for pos, (wid, qid) in enumerate(picks, 1):
            self.session.add(QuizAttempt(session_id=s.id, user_id=user_id, question_id=qid, word_id=wid, position=pos))
        await self.session.flush()
        return s.id

    async def current(self, user_id: uuid.UUID, session_id: uuid.UUID) -> Current | None:
        s = await self.session.get(QuizSession, session_id)
        if s is None or s.user_id != user_id or s.status != "open":
            return None
        row = (await self.session.execute(
            select(QuizAttempt, QuizQuestion).join(QuizQuestion, QuizQuestion.id == QuizAttempt.question_id)
            .where(QuizAttempt.session_id == session_id, QuizAttempt.answered_at.is_(None))
            .order_by(QuizAttempt.position).limit(1))).first()
        if row is None:
            return None
        a, q = row
        return Current(session_id, a.id, a.position, s.total, s.kind, q.payload, a.word_id)

    # ------------------------------------------------------------ answering
    async def answer(self, user_id: uuid.UUID, attempt_id: uuid.UUID, chosen: int | None, *, today, srs_params: srs.SrsParams,
                     now: datetime | None = None) -> AnswerResult:
        now = now or datetime.now(timezone.utc)
        row = (await self.session.execute(
            select(QuizAttempt, QuizQuestion, QuizSession).join(QuizQuestion, QuizQuestion.id == QuizAttempt.question_id)
            .join(QuizSession, QuizSession.id == QuizAttempt.session_id).where(QuizAttempt.id == attempt_id).with_for_update(of=QuizAttempt))).first()
        if row is None or row[0].user_id != user_id:
            raise ValidationFailure("That question is no longer available. Send /quiz to start again.")
        a, q, s = row
        p = q.payload
        correct_text = p["options"][p["answer_index"]]
        if a.answered_at is not None:       # double tap / retry: return the first result, change nothing
            return AnswerResult(bool(a.is_correct), True, p.get("explanation", ""), correct_text, s.status == "done",
                                s.correct, s.total)
        if chosen is not None and not 0 <= chosen < len(p["options"]):
            raise ValidationFailure("That answer isn't valid.")
        ok = score_answer(p["answer_index"], chosen)
        a.chosen_index, a.is_correct, a.answered_at = chosen, ok, now
        s.correct += 1 if ok else 0
        uw = (await self.session.execute(select(UserWord).where(UserWord.user_id == user_id, UserWord.word_id == a.word_id)
                                         .with_for_update())).scalar_one_or_none()
        if uw is not None:
            new = srs.apply_review(srs.SrsState(uw.ease, uw.interval_days, uw.consecutive_successes, uw.successes, uw.failures,
                                                uw.last_review_at, uw.next_due_at, uw.status), ok, now, srs_params)
            uw.ease, uw.interval_days, uw.consecutive_successes = new.ease, new.interval_days, new.consecutive_successes
            uw.successes, uw.failures, uw.last_review_at, uw.next_due_at = new.successes, new.failures, new.last_review_at, new.next_due_at
            uw.status, uw.retention_score = new.status, new.retention_score
        await self.session.flush()
        remaining = await self.session.scalar(select(func.count()).select_from(QuizAttempt).where(
            QuizAttempt.session_id == s.id, QuizAttempt.answered_at.is_(None))) or 0
        result = AnswerResult(ok, False, p.get("explanation", ""), correct_text, remaining == 0, s.correct, s.total)
        progress = ProgressService(self.session)
        await progress.record_activity(user_id, today)
        if remaining == 0:
            s.status, s.finished_at = "done", now
            await self.session.flush()
            result.new_achievements = await progress.award(user_id, perfect_quiz=(s.correct == s.total and s.total >= 5))
            if s.kind == "quiz":
                result.promoted_to = await self._maybe_promote(user_id, s.level)
        return result

    async def _maybe_promote(self, user_id: uuid.UUID, level: int) -> int | None:
        rules = lr.LevelRules.from_settings(await get_system_setting(self.session, "level_rules") or {})
        rows = (await self.session.execute(select(QuizSession.level, QuizSession.correct, QuizSession.total).where(
            QuizSession.user_id == user_id, QuizSession.kind == "quiz", QuizSession.status == "done")
            .order_by(QuizSession.finished_at.desc()).limit(10))).all()
        decision = lr.evaluate(level, [lr.Assessment(*r) for r in rows], rules)
        if decision.action != "promote" or not await get_system_setting(self.session, "level_auto_promote"):
            return None
        profile = (await self.session.execute(select(UserProfile).where(UserProfile.user_id == user_id).with_for_update())).scalar_one()
        if profile.current_level != level:      # level changed meanwhile: never apply a stale decision
            return None
        profile.current_level, profile.level_provisional, profile.level_set_at = level + 1, False, utcnow()
        self.session.add(LevelHistory(user_id=user_id, old_level=level, new_level=level + 1, provisional=False,
                                      source="assessment", evidence=decision.evidence))
        await self.session.flush()
        return level + 1
