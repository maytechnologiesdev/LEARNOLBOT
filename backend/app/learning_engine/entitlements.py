"""Tier + content cap. N5: Pro means an ACTIVE, unexpired subscription (checked against the clock at read time, so
Pro stops the moment it expires even if the expiry job has not run yet). Everyone else is Free."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from app.core.settings_service import get_system_setting
from app.database.models import Subscription, User

TOP_LEVEL = 5


async def resolve_tier(session, telegram_id: int) -> str:
    now = datetime.now(timezone.utc)
    found = await session.scalar(
        select(Subscription.id).join(User, User.id == Subscription.user_id)
        .where(User.telegram_id == telegram_id, Subscription.status == "active", Subscription.expires_at > now).limit(1))
    return "pro" if found else "free"


async def content_cap(session, tier: str) -> int:
    """Highest vocabulary level this tier may RECEIVE. A free learner's level is never lowered; content is capped."""
    return TOP_LEVEL if tier == "pro" else int(await get_system_setting(session, "free_content_cap_level"))
