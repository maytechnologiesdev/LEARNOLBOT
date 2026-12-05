"""N2 DB tests (need PostgreSQL via TEST_DATABASE_URL_SYNC; async code uses the same DB through asyncpg)."""
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.errors import ValidationFailure
from app.core.settings_service import SettingsService
from app.database.models import LevelHistory, User, UserProfile, UserSettings
from app.learning_engine import placement as pl
from app.learning_engine.level_service import LevelService
from app.users.service import UserService
from app.users.settings_service import UserSettingsService
from tests.conftest import TEST_URL

pytestmark = pytest.mark.db


@pytest.fixture
async def session(engine):
    with Session(engine) as s:       # make sure defaults exist (free_daily_word_limit)
        SettingsService(s).ensure_defaults()
        s.commit()
    eng = create_async_engine(TEST_URL.replace("+psycopg", "+asyncpg"))
    async with async_sessionmaker(eng, expire_on_commit=False)() as s:
        yield s
    await eng.dispose()


async def _count(s, model):
    return await s.scalar(select(func.count()).select_from(model))


async def test_register_creates_user_profile_and_settings_once(session):
    svc = UserService(session)
    uid1 = await svc.register(111, "alice")
    uid2 = await svc.register(111, "alice")           # repeated Accept tap
    await session.commit()
    assert uid1 == uid2
    for model in (User, UserProfile, UserSettings):
        assert await _count(session, model) == 1
    ctx = await svc.load_context(111)
    assert ctx.level is None and ctx.timezone == "Africa/Lagos"
    assert ctx.daily_word_count == 5 and ctx.reminders_enabled and not ctx.is_onboarded


async def test_username_change_does_not_create_a_second_user(session):
    svc = UserService(session)
    await svc.register(222, "old_name")
    await svc.register(222, "new_name")
    await svc.sync_username(222, "newest")
    await session.commit()
    assert await _count(session, User) == 1
    assert (await svc.load_context(222)).username == "newest"


async def test_unknown_user_has_no_context(session):
    assert await UserService(session).load_context(999) is None
    assert await _count(session, User) == 0


async def test_unreachable_flag_round_trip(session):
    svc = UserService(session)
    await svc.register(444, "x")
    await svc.mark_unreachable(444)
    assert (await svc.load_context(444)).is_reachable is False
    await svc.mark_reachable(444)
    assert (await svc.load_context(444)).is_reachable is True


async def test_placement_result_is_stored_with_evidence(session):
    svc = UserService(session)
    uid = await svc.register(555, "p")
    st = pl.PlacementState(seed=1)
    while (q := pl.advance(st)) is not None:
        pl.record_answer(st, st.current_order.index(q.answer))
    result = pl.compute_result(st.answers)
    await LevelService(session).record_placement(uid, result)
    await session.commit()
    ctx = await svc.load_context(555)
    assert ctx.level == 5 and ctx.level_provisional and ctx.is_onboarded
    row = await session.scalar(select(LevelHistory))
    assert row.source == "placement" and row.old_level is None and len(row.evidence["questions"]) == 10


async def test_preferences_are_validated_and_stored(session):
    uid = await UserService(session).register(666, "q")
    prefs = UserSettingsService(session)
    await prefs.set_delivery_time(uid, "0930")
    await prefs.set_timezone(uid, "Europe/London")
    await prefs.set_daily_word_count(uid, 3)
    await prefs.set_reminders(uid, False)
    ctx = await UserService(session).load_context(666)
    assert (str(ctx.delivery_time), ctx.timezone, ctx.daily_word_count, ctx.reminders_enabled) == ("09:30:00", "Europe/London", 3, False)
    for bad in (lambda: prefs.set_daily_word_count(uid, 6), lambda: prefs.set_timezone(uid, "Nope/Nope"),
                lambda: prefs.set_delivery_time(uid, "99:99")):
        with pytest.raises(ValidationFailure):
            await bad()


def test_models_match_migrations_exactly(engine):
    """Autogenerate must find NO difference between the migrated database and the models."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from app.database.base import Base

    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []
