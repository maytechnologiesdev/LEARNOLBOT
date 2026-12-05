"""LevelService: stores a learner's level and the evidence for it. No Telegram, no aiogram."""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ValidationFailure
from app.database.base import utcnow
from app.database.models import LevelHistory, UserProfile
from app.learning_engine.placement import PlacementResult


class LevelService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def record_placement(self, user_id: uuid.UUID, result: PlacementResult) -> LevelHistory:
        """Set the learner's PROVISIONAL level and append the evidence to level_history (same transaction)."""
        profile = (await self.session.execute(
            select(UserProfile).where(UserProfile.user_id == user_id).with_for_update()
        )).scalar_one_or_none()
        if profile is None:
            raise ValidationFailure("Please send /start first so I can set up your account.")
        entry = LevelHistory(user_id=user_id, old_level=profile.current_level, new_level=result.level,
                             provisional=result.provisional, source="placement", evidence=result.evidence)
        self.session.add(entry)
        profile.current_level = result.level
        profile.level_provisional = result.provisional
        profile.level_set_at = utcnow()
        await self.session.flush()
        return entry
