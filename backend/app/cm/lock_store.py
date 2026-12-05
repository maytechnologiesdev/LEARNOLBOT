"""SQL side of the classroom lock (Phase 4): the LockRepo methods, as a mixin for the session repository.

The permission backup (cm_permission_backups, Phase 0) is the one RESTORING reads. cm_lock_state records the lock itself (who, when,
confirmed or not) and holds a copy of the original permissions for the page and the audit. A backup and its lock record are always
created together and closed together, in one transaction, so they cannot disagree.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select, update

from app.administration.audit import audit
from app.cm import classroom_lock as L
from app.cm import store
from app.database.models import CmPermissionBackup
from app.database.models.cm_class_models import CmLockState


class SqlLockMixin:
    """Needs `self.s` (a SQLAlchemy session). Every method ends its transaction, like the rest of the repository."""

    def open_backup(self, chat_id):
        row = self.s.scalar(select(CmPermissionBackup).where(CmPermissionBackup.chat_id == chat_id, CmPermissionBackup.restored_at.is_(None))
                            .order_by(CmPermissionBackup.saved_at))               # oldest first: that one holds the true original
        out = L.Backup(row.id, dict(row.original_permissions)) if row is not None else None
        self.s.commit()
        return out

    def begin_lock(self, chat_id, session_id, permissions, now, reuse_backup_id):
        if reuse_backup_id is None:
            backup = store.save_permission_backup(self.s, chat_id, session_id, permissions)
            if backup is None:                                                    # lost a race with another writer: use theirs, never overwrite
                backup = self.s.scalar(select(CmPermissionBackup).where(CmPermissionBackup.chat_id == chat_id, CmPermissionBackup.restored_at.is_(None))
                                       .order_by(CmPermissionBackup.saved_at))
            backup_id, original = backup.id, dict(backup.original_permissions)
        else:
            backup_id = reuse_backup_id
            original = dict(self.s.get(CmPermissionBackup, backup_id).original_permissions)
        open_row = self.s.scalar(select(CmLockState).where(CmLockState.chat_id == chat_id, CmLockState.unlocked_at.is_(None)).with_for_update())
        if open_row is None:
            self.s.add(CmLockState(chat_id=chat_id, session_id=session_id, backup_id=backup_id, status="locking", original_permissions=original, created_at=now))
        else:                                                                     # a crash left a record: the new class takes it over
            open_row.session_id, open_row.backup_id, open_row.status = session_id, backup_id, "locking"
        self.s.commit()
        return backup_id

    def confirm_lock(self, chat_id, now):
        self.s.execute(update(CmLockState).where(CmLockState.chat_id == chat_id, CmLockState.unlocked_at.is_(None)).values(status="locked", locked_at=now))
        audit(self.s, "bot", "cm.lock.lock", f"chat:{chat_id}", None, {"at": now.isoformat()})              # Phase 9: a lock is an audited bot action, like an unlock
        self.s.commit()

    def end_lock(self, chat_id, backup_id, now, reason):
        if backup_id is not None:
            store.mark_restored(self.s, backup_id, reason)
        self.s.execute(update(CmLockState).where(CmLockState.chat_id == chat_id, CmLockState.unlocked_at.is_(None))
                       .values(status="unlocked", unlocked_at=now, unlock_reason=reason[:300]))
        audit(self.s, "bot", "cm.lock.restore", f"chat:{chat_id}", None, {"reason": reason[:300], "backup": backup_id})     # every path that opens the group again lands here
        self.s.commit()

    def lock_held(self, chat_id, session_id):
        row = self.s.scalar(select(CmLockState).where(CmLockState.chat_id == chat_id, CmLockState.unlocked_at.is_(None)))
        ok = row is not None and row.status == "locked" and row.session_id == session_id
        self.s.commit()
        return ok
