"""UserSettingsService: a learner's own preferences (delivery time, timezone, daily words, reminders).

Not to be confused with app.core.settings_service.SettingsService, which holds ADMIN-managed system settings.
"""
from __future__ import annotations

import uuid
from datetime import time

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ValidationFailure
from app.core.settings_service import get_system_setting
from app.database.base import utcnow
from app.database.models import UserSettings
from app.users.validation import parse_delivery_time, validate_daily_word_count, validate_timezone

_NO_PROFILE = "Please send /start first so I can set up your account."


class UserSettingsService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def daily_word_limit(self) -> int:
        """Highest daily word count this learner may choose. Free plan only until phase N5 adds plans."""
        return int(await get_system_setting(self.session, "free_daily_word_limit"))

    async def _update(self, user_id: uuid.UUID, **values) -> None:
        result = await self.session.execute(
            update(UserSettings).where(UserSettings.user_id == user_id).values(updated_at=utcnow(), **values))
        if result.rowcount == 0:
            raise ValidationFailure(_NO_PROFILE)

    async def set_timezone(self, user_id: uuid.UUID, tz_name: str) -> str:
        validated = validate_timezone(tz_name)
        await self._update(user_id, timezone=validated)
        return validated

    async def set_delivery_time(self, user_id: uuid.UUID, value: str) -> time:
        parsed = parse_delivery_time(value)
        await self._update(user_id, delivery_time=parsed)
        return parsed

    async def set_daily_word_count(self, user_id: uuid.UUID, count: int) -> int:
        validated = validate_daily_word_count(count, await self.daily_word_limit())
        await self._update(user_id, daily_word_count=validated)
        return validated

    async def set_reminders(self, user_id: uuid.UUID, enabled: bool) -> bool:
        await self._update(user_id, reminders_enabled=bool(enabled))
        return bool(enabled)
