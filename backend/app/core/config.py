"""Environment settings (Pydantic Settings). Secrets come from env / secret manager only."""
from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core import dburl


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)   # a blank KEY= in .env means "unset"

    app_env: str = "development"
    log_level: str = "INFO"
    persist_warning_logs: bool = True               # N6: WARNING+ lines are also written to system_logs for /logs

    database_url: str = "postgresql+asyncpg://learnol:learnol@postgres:5432/learnol"
    database_url_sync: str = "postgresql+psycopg://learnol:learnol@postgres:5432/learnol"
    db_pool_size: int = 5          # keep tiny in serverless mode
    db_max_overflow: int = 5

    redis_url: str = "redis://redis:6379/0"

    @field_validator("database_url")
    @classmethod
    def _async_db_url(cls, v: str) -> str:
        return dburl.async_url(v)

    @field_validator("database_url_sync")
    @classmethod
    def _sync_db_url(cls, v: str) -> str:
        return dburl.sync_url(v)

    queue_backend: str = Field("celery", pattern="^(celery|serverless)$")
    scheduler_backend: str = Field("celery_beat", pattern="^(celery_beat|serverless)$")

    internal_signing_secret: str = "change-me"      # signs /internal/* requests
    master_encryption_key: str = "change-me"        # never stored in the DB
    activation_code_pepper: str = "change-me"       # HMAC pepper, never in the DB

    super_admin_telegram_id: int | None = None      # seeded as Super Admin on startup; when set it is THE owner and the username below is not used
    owner_telegram_username: str = ""                # one bot: the owner's @username; bound to their numeric ID on first private message (app/administration/owner.py)
    cm_channel_id: int = -1003851239703             # channel/group module: section 0 of the build document
    cm_group_id: int = -1003974566041
    telegram_student_bot_token: str = ""
    telegram_admin_bot_token: str = ""             # RETIRED (one bot): only read by `python -m bots.set_webhook --retire-admin`
    # Webhook secrets (A2): one per bot, sent by Telegram in X-Telegram-Bot-Api-Secret-Token.
    # Allowed characters A-Z a-z 0-9 _ - (1-256). Empty = webhook rejects everything (fail closed).
    telegram_student_webhook_secret: str = ""
    telegram_admin_webhook_secret: str = ""        # RETIRED (one bot): unused
    public_base_url: str = ""                       # https://bot.example.com (used by the set-webhook script)

    # Gemini (phase N3: ONE key, ONE model). The model id is whatever N0's real models-list check verified.
    gemini_api_key: str = ""
    gemini_model_id: str = ""

    # N5: where learners are sent to pay, and the admin website.
    payment_contact_url: str = "https://t.me/MAYTECHNOLOGIES"
    admin_web_username: str = "MAYTECHNOLOGIES"
    admin_web_initial_password: str = ""            # used ONCE to create the account if it does not exist; then remove it from .env
    admin_web_session_secret: str = ""              # signs login cookies; empty = admin website refuses logins (fail closed)
    admin_web_session_minutes: int = 120

    support_contact: str = ""                       # shown to suspended learners if set
    heartbeat_ping_url: str = ""                    # dead-man's-switch: GET this https URL every 5 min (healthchecks.io style); empty = off

    default_timezone: str = "Africa/Lagos"
    update_dedup_ttl_seconds: int = 24 * 3600

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
