"""UserService: registration, identity snapshot, reachability. No Telegram, no aiogram."""
from __future__ import annotations

import uuid
from datetime import datetime, time, timezone

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import utcnow
from app.database.models import User, UserProfile, UserSettings
from app.users.dto import LearnerContext
from app.users.validation import validate_timezone


class UserService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def load_context(self, telegram_id: int) -> LearnerContext | None:
        """One query: the learner plus their profile and settings."""
        row = (await self.session.execute(
            select(User, UserProfile, UserSettings)
            .join(UserProfile, UserProfile.user_id == User.id, isouter=True)
            .join(UserSettings, UserSettings.user_id == User.id, isouter=True)
            .where(User.telegram_id == telegram_id)
        )).first()
        if row is None:
            return None
        user, profile, settings = row
        return LearnerContext(
            user_id=user.id, telegram_id=user.telegram_id, username=user.username_snapshot, status=user.status,
            is_reachable=user.is_reachable,
            level=profile.current_level if profile else None,
            level_provisional=profile.level_provisional if profile else True,
            timezone=settings.timezone if settings else "Africa/Lagos",
            delivery_time=settings.delivery_time if settings else time(8, 0),
            daily_word_count=settings.daily_word_count if settings else 5,
            reminders_enabled=settings.reminders_enabled if settings else True,
        )

    async def register(self, telegram_id: int, username: str | None,
                       default_timezone: str = "Africa/Lagos") -> uuid.UUID:
        """Create (or find) the learner by NUMERIC Telegram ID. Idempotent.

        The username is only a snapshot: a changed username updates the same row. Profile and settings
        rows are created with defaults.
        """
        validate_timezone(default_timezone)
        username = _clean_username(username)
        now = utcnow()
        user_id = (await self.session.execute(
            pg_insert(User).values(telegram_id=telegram_id, username_snapshot=username)
            .on_conflict_do_update(index_elements=[User.telegram_id],
                                   set_={"username_snapshot": username, "updated_at": now})
            .returning(User.id)
        )).scalar_one()
        await self.session.execute(
            pg_insert(UserProfile).values(user_id=user_id).on_conflict_do_nothing(index_elements=[UserProfile.user_id]))
        await self.session.execute(
            pg_insert(UserSettings).values(user_id=user_id, timezone=default_timezone)
            .on_conflict_do_nothing(index_elements=[UserSettings.user_id]))
        return user_id

    async def sync_username(self, telegram_id: int, username: str | None) -> None:
        """Keep the snapshot fresh. Writes nothing when it is unchanged."""
        username = _clean_username(username)
        await self.session.execute(
            update(User).where(User.telegram_id == telegram_id, User.username_snapshot.is_distinct_from(username))
            .values(username_snapshot=username, updated_at=utcnow()))

    async def mark_unreachable(self, telegram_id: int) -> None:
        """The learner blocked the bot (or deleted the chat). A normal state, not an incident."""
        await self.session.execute(
            update(User).where(User.telegram_id == telegram_id, User.is_reachable.is_(True))
            .values(is_reachable=False, unreachable_at=datetime.now(timezone.utc), updated_at=utcnow()))

    async def mark_reachable(self, telegram_id: int) -> None:
        await self.session.execute(
            update(User).where(User.telegram_id == telegram_id, User.is_reachable.is_(False))
            .values(is_reachable=True, unreachable_at=None, updated_at=utcnow()))


def _clean_username(username: str | None) -> str | None:
    if not username:
        return None
    return username.strip().lstrip("@")[:64] or None
