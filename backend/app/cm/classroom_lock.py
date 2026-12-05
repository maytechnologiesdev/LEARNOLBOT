"""The classroom lock (Phase 4). Pure: standard library only; Telegram and the database are passed in.

A class locks the group so learners answer by poll and button, not by writing. The one thing that must never happen is a group left
locked with nobody able to unlock it, so the order of every step is chosen for that:

    lock:    read the group's REAL permissions  ->  save them (a permission backup + the lock record) in one transaction
             ->  only then restrict the group  ->  mark the lock confirmed
    unlock:  restore the saved permissions  ->  only then mark the backup restored and the lock record closed

If the process dies between any two of these, a backup exists that has not been restored, and three independent things find it:
the startup recovery (a group locked with no running class), the reconciler that runs every minute (a lock whose session is paused, done,
cancelled or gone), and the Unlock now button. A backup is never overwritten while it is open, so a second lock after a crash cannot
save the already-locked permissions as if they were the originals.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.cm import class_rules as K


@dataclass(frozen=True)
class Backup:
    id: int
    permissions: dict


class LockRepo(Protocol):
    def open_backup(self, chat_id: int) -> Backup | None: ...
    def begin_lock(self, chat_id: int, session_id: int | None, permissions: dict, now: datetime, reuse_backup_id: int | None) -> int: ...
    def confirm_lock(self, chat_id: int, now: datetime) -> None: ...
    def end_lock(self, chat_id: int, backup_id: int | None, now: datetime, reason: str) -> None: ...
    def lock_held(self, chat_id: int, session_id: int) -> bool: ...


class LockGateway(Protocol):
    async def chat_permissions(self, chat_id: int) -> dict: ...
    async def set_chat_permissions(self, chat_id: int, permissions: dict) -> None: ...


async def lock(repo: LockRepo, gw: LockGateway, chat_id: int, session_id: int | None, now: datetime) -> str:
    """Returns 'locked'. Raises whatever Telegram raises; the caller's job retries, and the backup is already safe."""
    existing = repo.open_backup(chat_id)
    if existing is None:
        original = await gw.chat_permissions(chat_id)
        repo.begin_lock(chat_id, session_id, original, now, None)
    else:                                                      # a crash left a backup: its permissions are the originals, keep them
        original = existing.permissions
        repo.begin_lock(chat_id, session_id, original, now, existing.id)
    await gw.set_chat_permissions(chat_id, K.locked_permissions(original))
    repo.confirm_lock(chat_id, now)
    return "locked"


async def unlock(repo: LockRepo, gw: LockGateway, chat_id: int, now: datetime, reason: str) -> str:
    """'unlocked' or 'not_locked'. Raises if Telegram refuses; nothing is marked restored until Telegram accepted the restore."""
    b = repo.open_backup(chat_id)
    if b is None:
        repo.end_lock(chat_id, None, now, reason)              # close any lock record that has no backup left
        return "not_locked"
    await gw.set_chat_permissions(chat_id, b.permissions)
    repo.end_lock(chat_id, b.id, now, reason)
    return "unlocked"


def reconcile(open_locks: list[tuple[int, int | None, str | None, datetime]], now: datetime, grace_seconds: int = 120) -> list[int]:
    """Which chats should be unlocked now. `open_locks` = (chat_id, session_id, that session's status or None, when the lock began).
    A lock is kept while its session is scheduled or running; a lock younger than the grace period is left alone (the class is still
    starting); every other open lock is released."""
    out = []
    for chat_id, _session, status, since in open_locks:
        if status in ("scheduled", "running"):
            continue
        if (now - since).total_seconds() < grace_seconds:
            continue
        out.append(chat_id)
    return out
