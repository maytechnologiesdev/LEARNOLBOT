"""N4/L4 + error-audit DB tests (need PostgreSQL via TEST_DATABASE_URL_SYNC; skipped otherwise)."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.incidents import query as q
from app.incidents.context import bot_error_context
from app.incidents.service import IncidentService

pytestmark = pytest.mark.db


def test_audited_error_stores_who_what_and_what_user_saw(factory):
    with factory() as s:
        ctx = bot_error_context(service="bot", telegram_id=4242, callback_data="qa:abc:1", update_kind="callback_query",
                                user_message="Something went wrong on our side.", learner_level=3)
        IncidentService.record_in_session(s, RuntimeError("boom password=hunter2"), ctx)
        s.commit()
        rows = q.recent_errors(s, limit=5)
    assert len(rows) == 1
    r = rows[0]
    assert r.telegram_id == 4242 and r.activity == "pressed a button: answering a quiz question"
    assert r.user_message.startswith("Something went wrong") and "hunter2" not in r.issue
    assert r.occurred_at > datetime.now(timezone.utc) - timedelta(minutes=1)


def test_filter_by_user_summary_and_prefix_lookup(factory):
    with factory() as s:
        for tg in (1, 2, 2):
            IncidentService.record_in_session(s, ValueError(f"bad {tg}"), bot_error_context(service="bot", telegram_id=tg, text="/quiz"))
        s.commit()
        assert len(q.recent_errors(s, telegram_id=2)) == 2
        total, users, open_n, top = q.today_summary(s)
        assert total == 3 and users == 2 and open_n >= 2 and top
        first = q.recent_errors(s, limit=1)[0]
        found = q.find_error(s, first.event_id[:8])
        assert found is not None and found.event_id == first.event_id and found.traceback
        assert q.find_error(s, "zzzz") is None and q.find_error(s, "not-hex!") is None


def test_user_facing_errors_are_not_audited(factory):
    from app.core.errors import ValidationFailure

    with factory() as s:
        assert IncidentService.record_in_session(s, ValidationFailure("Please finish setup"), {"service": "bot"}) is None


def test_migration_0004_tables_exist(engine):
    with engine.connect() as c:
        names = set(c.execute(text("select table_name from information_schema.tables where table_schema='public'")).scalars())
    assert {"user_words", "delivery_log", "quiz_questions", "quiz_sessions", "quiz_attempts", "user_achievements",
            "user_progress", "word_explanations", "sentence_attempts"} <= names
