"""ProgressService: streaks, achievements and the progress summary. No Telegram."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import utcnow
from app.database.models import QuizAttempt, QuizSession, UserAchievement, UserProgress
from app.learning_engine import progress as pg
from app.learning_engine.repository import learner_counts


class ProgressService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def _row(self, user_id: uuid.UUID) -> UserProgress:
        await self.session.execute(pg_insert(UserProgress).values(user_id=user_id, created_at=utcnow(), updated_at=utcnow())
                                   .on_conflict_do_nothing(constraint="uq_user_progress_user_id"))
        return (await self.session.execute(select(UserProgress).where(UserProgress.user_id == user_id).with_for_update())).scalar_one()

    async def record_activity(self, user_id: uuid.UUID, today: date) -> int:
        row = await self._row(user_id)
        row.streak, row.longest_streak = pg.update_streak(row.last_active_date, row.streak, row.longest_streak, today)
        row.last_active_date = today
        await self.session.flush()
        return row.streak

    async def award(self, user_id: uuid.UUID, *, perfect_quiz: bool = False) -> list[str]:
        learned, mastered = await learner_counts(self.session, user_id)
        quizzes = await self.session.scalar(select(func.count()).select_from(QuizSession).where(
            QuizSession.user_id == user_id, QuizSession.status == "done")) or 0
        streak = (await self._row(user_id)).streak
        have = set(await self.session.scalars(select(UserAchievement.code).where(UserAchievement.user_id == user_id)))
        new = pg.newly_earned(pg.Stats(learned, mastered, quizzes, streak, perfect_quiz), have)
        for code in new:
            await self.session.execute(pg_insert(UserAchievement).values(user_id=user_id, code=code, earned_at=utcnow())
                                       .on_conflict_do_nothing(constraint="uq_user_achievements_code"))
        return new

    async def summary(self, user_id: uuid.UUID, level: int | None, needed_assessments: int) -> dict:
        learned, mastered = await learner_counts(self.session, user_id)
        row = await self._row(user_id)
        answered = await self.session.scalar(select(func.count()).select_from(QuizAttempt).where(
            QuizAttempt.user_id == user_id, QuizAttempt.is_correct.is_not(None))) or 0
        right = await self.session.scalar(select(func.count()).select_from(QuizAttempt).where(
            QuizAttempt.user_id == user_id, QuizAttempt.is_correct.is_(True))) or 0
        at_level = await self.session.scalar(select(func.count()).select_from(QuizSession).where(
            QuizSession.user_id == user_id, QuizSession.kind == "quiz", QuizSession.status == "done",
            QuizSession.level == level)) if level else 0
        codes = list(await self.session.scalars(select(UserAchievement.code).where(UserAchievement.user_id == user_id)))
        return {"learned": learned, "mastered": mastered, "streak": row.streak, "longest": row.longest_streak,
                "accuracy": round(100 * right / answered) if answered else None,
                "promotion_pct": pg.promotion_progress(at_level or 0, needed_assessments), "achievements": codes}
