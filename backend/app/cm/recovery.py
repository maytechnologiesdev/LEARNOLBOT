"""Startup recovery planning. Pure.

Rule from Phase 0: on every start, running and unfinished sessions are resumed (they are chains of keyed jobs, see
jobs.recover_stuck) and permissions are restored for any chat that is locked without an active session.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable


@dataclass(frozen=True)
class Backup:
    id: int
    chat_id: int
    session_id: int | None
    original_permissions: dict
    saved_at: datetime
    restored_at: datetime | None = None


# Later phases register a function returning the ids of sessions that are running or paused right now.
_SESSION_PROVIDERS: list[Callable[[], set[int]]] = []


def register_session_provider(fn: Callable[[], set[int]]) -> None:
    _SESSION_PROVIDERS.append(fn)


def active_session_ids() -> set[int]:
    out: set[int] = set()
    for fn in _SESSION_PROVIDERS:
        out |= set(fn())
    return out


def backups_to_restore(backups: list[Backup], active_sessions: set[int]) -> list[Backup]:
    """Unrestored backups whose session is not active. Newest per chat only is NOT enough: restore every unrestored
    one oldest-first so the final state is the earliest saved (the true original) permissions."""
    pending = [b for b in backups if b.restored_at is None and (b.session_id is None or b.session_id not in active_sessions)]
    return sorted(pending, key=lambda b: (b.chat_id, b.saved_at))


def may_save_backup(existing_unrestored: list[Backup]) -> bool:
    """Never save a second backup while one is unrestored: the chat is already locked, so what Telegram reports now
    is the LOCKED state, and saving it as 'original' would make the lock permanent."""
    return not existing_unrestored
