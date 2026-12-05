"""DB tests need a real PostgreSQL (JSONB + ON CONFLICT + triggers). Skipped if TEST_DATABASE_URL_SYNC is unset."""
import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

TEST_URL = os.environ.get("TEST_DATABASE_URL_SYNC")


def pytest_collection_modifyitems(config, items):
    if TEST_URL:
        return
    skip = pytest.mark.skip(reason="TEST_DATABASE_URL_SYNC not set")
    for item in items:
        if "db" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def engine():
    from alembic import command
    from alembic.config import Config

    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", TEST_URL)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    eng = create_engine(TEST_URL)
    yield eng
    eng.dispose()


@pytest.fixture
def factory(engine):
    return sessionmaker(engine, expire_on_commit=False)


@pytest.fixture(autouse=True)
def _clean(request):
    yield
    if "db" in request.keywords and TEST_URL:
        eng = create_engine(TEST_URL)
        with eng.begin() as c:
            c.execute(text("TRUNCATE word_status_history, vocabulary_reviews, words, vocabulary_generation_jobs, word_categories, "
                           "notification_logs, announcements, incident_affected_users, incident_events, incidents, dead_letter_jobs, "
                           "setting_history, system_settings, activation_attempts, activation_lockouts, admin_notifications, admin_web_accounts, "
                           "subscription_plans, cm_dead_jobs, cm_jobs, cm_alerts, cm_activity_log, cm_admins, cm_settings, cm_chats, "
                           "cm_updates_seen, cm_permission_backups, users RESTART IDENTITY CASCADE"))
        eng.dispose()
