"""Run on every start (and callable from the dashboard): resume interrupted work, then undo any lock left behind."""
from __future__ import annotations

import asyncio

from app.cm import jobs, recovery  # noqa: F401
from app.cm import store
from app.cm.gateway import ChatGateway
from app.core.logging import get_logger
from app.database.session import sync_session

log = get_logger("cm_startup")
recovery.register_session_provider(lambda: __import__("app.cm.session_store", fromlist=["x"]).active_session_ids())   # Phase 3: running and paused sessions


async def run_startup_recovery(gateway: ChatGateway | None) -> dict[str, int]:
    return await asyncio.to_thread(_sync_part) | await _restore(gateway)


def _alert(session):
    return lambda sev, typ, chat, msg: store.raise_alert(session, sev, typ, chat, msg)


def _sync_part() -> dict[str, int]:
    with sync_session() as session:
        n = jobs.recover_stuck(store.SqlJobStore(session), _alert(session), store.now_utc())
        session.commit()
    from app.cm import session_store
    watched = session_store.watch_sessions()           # Phase 3: a running session whose step job is missing is queued again, at its exact cursor
    return {"jobs_resumed": n, "sessions_requeued": watched["requeued"], "sessions_paused": watched["paused"]}


async def _restore(gateway: ChatGateway | None) -> dict[str, int]:
    """Permissions restore for every chat locked without an active session. Each restore is its own transaction, so
    one chat that Telegram refuses cannot stop the others; the failure becomes a critical alert."""
    with sync_session() as session:
        pending = store.pending_restores(session)
    restored = 0
    for b in pending:
        with sync_session() as session:
            try:
                if gateway is None:
                    raise RuntimeError("no Telegram connection is available")
                await gateway.set_chat_permissions(b.chat_id, b.original_permissions)
                store.mark_restored(session, b.id)
                store.log_activity(session, b.chat_id, "permissions.restored_on_startup", {"backup_id": b.id})
                restored += 1
            except Exception as exc:  # noqa: BLE001
                store.raise_alert(session, "critical", "restore_failed", b.chat_id,
                                  f"The chat is still locked and its permissions could not be restored: {exc}")
            session.commit()
    return {"permissions_restored": restored}
