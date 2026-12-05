import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from tests.conftest import TEST_URL

pytestmark = pytest.mark.db

N1_TABLES = {"users", "admin_users", "admin_roles", "admin_permissions", "admin_role_permissions", "admin_audit_logs",
             "system_settings", "setting_history", "incidents", "incident_events", "incident_affected_users",
             "system_logs", "dead_letter_jobs"}


def test_upgrade_and_downgrade_cleanly():
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", TEST_URL)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    assert N1_TABLES <= set(inspect(create_engine(TEST_URL)).get_table_names())
    command.downgrade(cfg, "base")
    assert not (N1_TABLES & set(inspect(create_engine(TEST_URL)).get_table_names()))
    command.upgrade(cfg, "head")
