"""Per-update service bundle handed to handlers (keeps handler signatures small)."""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.kv import KeyValueStore
from app.ai.gateway import AIGateway
from app.ai.service import AssistService
from app.learning_engine.delivery import DeliveryService
from app.learning_engine.level_service import LevelService
from app.learning_engine.progress_service import ProgressService
from app.learning_engine.quiz_service import QuizService
from app.learning_engine.placement_flow import PlacementFlow
from app.users.service import UserService
from app.users.settings_service import UserSettingsService


@dataclass
class StudentServices:
    session: AsyncSession
    kv: KeyValueStore
    settings: Settings

    def __post_init__(self):
        self.users = UserService(self.session)
        self.prefs = UserSettingsService(self.session)
        self.levels = LevelService(self.session)
        self.placement = PlacementFlow(self.kv)
        self.delivery = DeliveryService(self.session)
        self.quiz = QuizService(self.session)
        self.progress = ProgressService(self.session)
        self.ai = AIGateway(self.kv)
        self.assist = AssistService(self.session, self.ai)

    @property
    def show_coming_soon(self) -> bool:
        return self.settings.app_env == "development"   # production menu lists built features only
