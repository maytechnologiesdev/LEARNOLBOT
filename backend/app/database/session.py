"""Async engine (API/bots, asyncpg) and separate sync engine (background tasks, psycopg)."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings


_async_engines: dict[int, tuple[object, object]] = {}     # id(loop) -> (loop, engine)


def get_async_engine():
    """One async engine per running event loop.

    asyncpg connections belong to the loop that opened them. The API has one long-lived loop (so one engine); a Celery
    task calls asyncio.run() each time (a new loop), and reusing the old engine there fails with 'attached to a
    different loop' (found in the N6 audit of N4/N5). Engines of loops that have since closed are discarded.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    cached = _async_engines.get(id(loop))
    if cached is not None and cached[0] is loop:
        return cached[1]
    for key, (old_loop, old_engine) in list(_async_engines.items()):
        if old_loop is not None and old_loop.is_closed():
            old_engine.sync_engine.dispose(close=False)       # its sockets died with the loop; just drop the pool
            del _async_engines[key]
    s = get_settings()
    engine = create_async_engine(s.database_url, pool_size=s.db_pool_size, max_overflow=s.db_max_overflow, pool_pre_ping=True)
    _async_engines[id(loop)] = (loop, engine)
    return engine


@lru_cache
def get_sync_engine():
    s = get_settings()
    return create_engine(s.database_url_sync, pool_size=s.db_pool_size, max_overflow=s.db_max_overflow,
                         pool_pre_ping=True)


def async_session_factory() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_async_engine(), expire_on_commit=False)


def sync_session_factory() -> sessionmaker[Session]:
    return sessionmaker(get_sync_engine(), expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with async_session_factory()() as session:
        yield session


@contextmanager
def sync_session():
    with sync_session_factory()() as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
