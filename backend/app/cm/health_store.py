"""SQL side of the Phase 9 health sweep: what is measured in the database, and the raise/resolve of its alerts."""
from __future__ import annotations

import time
from datetime import datetime, timedelta

import json

from sqlalchemy import select, text

from app.cm import assign_store, channel_store, class_store, group_store, session_store, sound_store, store, report_store, test_store
from app.database.models import CmAlert, CmChat, CmHealthSnapshot, CmSession
from app.database.models.cm_class_models import CmLockState
from app.database.session import sync_session


class SqlHealthRepo:
    def __init__(self, session):
        self.s = session

    def gather(self, now: datetime) -> dict:
        c = {**store.counts(self.s), **channel_store.channel_counts(self.s), **group_store.group_counts(self.s), **session_store.session_counts(self.s),
             **class_store.class_counts(self.s), **assign_store.assign_counts(self.s), **sound_store.sound_counts(self.s), **test_store.test_counts(self.s), **report_store.report_counts(self.s)}
        started = time.monotonic()
        self.s.execute(text("SELECT 1"))
        c["db_ms"] = (time.monotonic() - started) * 1000
        last = self.s.execute(text("SELECT max(received_at) FROM cm_updates_seen")).scalar()
        c["ever_received"] = last is not None
        if last is not None:
            c["minutes_since_update"] = (now - last).total_seconds() / 60
        row = self.s.execute(text("SELECT count(*), min(run_at) FROM cm_jobs WHERE status IN ('pending','retry') AND run_at < :t"), {"t": now - timedelta(minutes=5)}).first()
        c["jobs_overdue"] = int(row[0] or 0)
        c["oldest_overdue_minutes"] = ((now - row[1]).total_seconds() / 60) if row and row[1] else 0
        rows = self.s.execute(text(
            "SELECT s.id, count(DISTINCT r.learner_id) FROM cm_sessions s JOIN cm_questions q ON q.session_id = s.id JOIN cm_responses r ON r.question_id = q.id "
            "WHERE s.kind = 'class' AND s.status IN ('done','unfinished') GROUP BY s.id ORDER BY s.id DESC LIMIT 6")).all()
        c["responders_by_class"] = [int(r[1]) for r in rows]
        for kind in ("word", "idiom", "sound"):
            c["items_awaiting_review"] = c.get("items_awaiting_review", 0) + int(c.get(f"{kind}_flagged", 0))
        self.s.commit()
        return c

    # ------------------------------------------------------------------ the last measurement, for the Health page
    def save_snapshot(self, ind: dict, now: datetime) -> None:
        """Keep the sweep's measurement (webhook, Telegram, provider, server) where the web process can read it. One row, replaced each time."""
        data = json.loads(json.dumps(ind, default=str))
        row = self.s.get(CmHealthSnapshot, "latest")
        if row is None:
            self.s.add(CmHealthSnapshot(name="latest", taken_at=now, data=data))
        else:
            row.taken_at, row.data = now, data
        self.s.commit()

    def load_snapshot(self) -> tuple[dict, datetime | None]:
        row = self.s.get(CmHealthSnapshot, "latest")
        out = (dict(row.data), row.taken_at) if row else ({}, None)
        self.s.commit()
        return out

    def open_locks(self) -> list[tuple[int, str, datetime, bool]]:
        """(chat_id, title, locked since, a class is running in it) of every group that holds a lock right now."""
        rows = self.s.execute(select(CmLockState, CmSession.status, CmChat.title).outerjoin(CmSession, CmSession.id == CmLockState.session_id)
                              .outerjoin(CmChat, CmChat.chat_id == CmLockState.chat_id).where(CmLockState.unlocked_at.is_(None))).all()
        out = [(l.chat_id, t or str(l.chat_id), l.locked_at or l.created_at, st in ("scheduled", "running")) for l, st, t in rows]
        self.s.commit()
        return out

    def open_alert_rows(self) -> list[dict]:
        rows = self.s.scalars(select(CmAlert).where(CmAlert.status != "resolved")).all()
        out = [{"type": a.type, "severity": a.severity, "chat_id": a.chat_id, "message": a.message} for a in rows]
        self.s.commit()
        return out

    def alert(self, severity, type_, chat_id, message):
        store.raise_alert(self.s, severity, type_, chat_id, message)
        self.s.commit()

    def open_owned(self, types):
        rows = self.s.execute(select(CmAlert.type, CmAlert.chat_id).where(CmAlert.type.in_(types), CmAlert.status != "resolved")).all()
        self.s.commit()
        return [(r[0], r[1]) for r in rows]

    def resolve(self, type_, chat_id, note):
        row = self.s.scalar(select(CmAlert).where(CmAlert.type == type_, CmAlert.chat_id.is_(None) if chat_id is None else CmAlert.chat_id == chat_id,
                                                  CmAlert.status != "resolved").with_for_update())
        if row is not None:
            row.status, row.resolved_at, row.notes = "resolved", store.now_utc(), (row.notes + "\n" + note).strip()
        self.s.commit()


async def run_sweep(gw, kv) -> dict:
    from app.cm import health_sweep

    with sync_session() as session:
        return await health_sweep.run(SqlHealthRepo(session), gw, kv, store.now_utc())
