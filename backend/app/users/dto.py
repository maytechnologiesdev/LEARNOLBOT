"""Plain data returned by the user services (no ORM objects leak into handlers)."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import time


@dataclass(frozen=True)
class LearnerContext:
    user_id: uuid.UUID
    telegram_id: int
    username: str | None
    status: str                     # active | suspended
    is_reachable: bool
    level: int | None               # None until placement completes
    level_provisional: bool
    timezone: str
    delivery_time: time
    daily_word_count: int
    reminders_enabled: bool

    @property
    def is_suspended(self) -> bool:
        return self.status == "suspended"

    @property
    def is_onboarded(self) -> bool:
        return self.level is not None
