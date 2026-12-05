"""Idempotent startup seeding: permissions, default roles, Super Admin, default settings."""
from __future__ import annotations

from app.administration.service import seed_rbac, seed_super_admin
from app.core.config import get_settings
from app.core.settings_service import SettingsService
from app.database.session import sync_session
from app.subscriptions.service import seed_billing


def bootstrap() -> None:
    settings = get_settings()
    with sync_session() as session:
        seed_rbac(session)
        seed_super_admin(session, settings.super_admin_telegram_id)
        SettingsService(session).ensure_defaults()
        seed_billing(session)
        from app.cm.store import seed_chats
        seed_chats(session)                      # channel + group registered on first run (idempotent)
        from app.cm.group_store import seed_group_settings
        seed_group_settings(session)             # Phase 2: the group's settings row (management on)
        from app.admin_web.accounts import seed_web_admin
        seed_web_admin(session, settings.admin_web_username, settings.admin_web_initial_password)


if __name__ == "__main__":
    bootstrap()
    print("bootstrap complete")
