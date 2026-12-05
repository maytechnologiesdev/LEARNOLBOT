"""N6 background tasks (server: Celery; serverless: /internal/jobs/<n>). Same functions in both modes. All idempotent.

  broadcast.run          one BATCH of an announcement, then enqueues the next batch (each stays well inside the task limit)
  broadcast.reap_stuck   every 10 min: resume announcements that stopped making progress (never leave one stuck)
  admin.delete_message   removes a bot message later (the one that shows an activation code)

A broadcast is safe to retry at any point: notification_logs has a unique (announcement, learner) key, a learner who was
already sent / unreachable is skipped, and the keyset cursor only advances after a batch has been fully handled. The one
unavoidable gap is a hard crash in the instant between Telegram accepting a message and the log row being updated: that
single learner could receive the announcement twice. Everything else is exactly-once.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

from app.core.errors import RetryableError
from app.core.logging import get_logger
from app.core.queue import get_queue
from app.core.tasks import task

log = get_logger("admin_tasks")
MAX_BATCH = 40
STUCK_AFTER_MINUTES = 10


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _with_runtime(kind: str, work):
    from app.subscriptions.tasks import _with_runtime as shared          # one place builds a fresh Bot per run
    return await shared(kind, work)


@task("broadcast.run")
def run_broadcast(payload: dict) -> None:
    asyncio.run(_run_broadcast(uuid.UUID(str(payload["announcement_id"]))))


async def _run_broadcast(announcement_id: uuid.UUID) -> None:
    from app.core.kv import get_kv, kv_lock

    # One worker per announcement at a time: the reaper and the normal batch chain can both fire for the same broadcast.
    async with kv_lock(get_kv(), f"broadcast:{announcement_id}", ttl_seconds=60) as acquired:
        if not acquired:
            return                                                        # someone else is on it; the reaper resumes if they die
        prepared = _prepare_batch(announcement_id)
        if prepared is None:
            return                                                        # finished, cancelled or missing
        todo, text, cursor = prepared
        retry = await _with_runtime("student", lambda sender: _send_batch(sender, announcement_id, todo, text))
        _finish_batch(announcement_id, cursor, retry)
    if retry:
        raise RetryableError("telegram rate limited during broadcast")    # cursor NOT advanced; the retry resumes here
    get_queue().enqueue("broadcast.run", {"announcement_id": str(announcement_id)},
                        idempotency_key=f"broadcast:{announcement_id}:{cursor}")


def _prepare_batch(announcement_id: uuid.UUID):
    """Pick the next batch and open its log rows. None when there is nothing to send (finished / cancelled)."""
    from app.administration.audit import audit
    from app.administration.broadcast import BroadcastService
    from app.administration.notifications import AdminNotificationService
    from app.administration.segments import parse_segment
    from app.core.settings_service import SettingsService
    from app.database.session import sync_session

    with sync_session() as s:
        svc = BroadcastService(s)
        ann = svc.get(announcement_id, lock=True)
        if ann is None or ann.status in ("done", "cancelled"):
            return None
        if ann.status == "queued":
            ann.status, ann.started_at = "sending", _now()
        size = max(1, min(int(SettingsService(s).get("broadcast_batch_size")), MAX_BATCH))
        ids = svc.next_batch(parse_segment(ann.segment), ann.cursor_telegram_id, size)
        if not ids:                                                       # nobody left: finish
            svc.refresh_counts(ann)
            ann.status, ann.finished_at = "done", _now()
            AdminNotificationService(s).create(
                "broadcast_done", "Broadcast finished",
                f"Sent to {ann.sent_count} of {ann.recipients_total} learners ({ann.segment}). "
                f"Unreachable: {ann.unreachable_count}. Failed: {ann.failed_count}.", "announcement", str(ann.id))
            audit(s, "system", "broadcast.finish", str(ann.id), None,
                  {"sent": ann.sent_count, "unreachable": ann.unreachable_count, "failed": ann.failed_count})
            return None
        return svc.open_recipients(ann, ids), ann.text, ids[-1]           # committed on exit: pending rows exist before any send


def _finish_batch(announcement_id: uuid.UUID, cursor: int, retry: bool) -> None:
    from app.administration.broadcast import BroadcastService
    from app.database.session import sync_session

    with sync_session() as s:
        svc = BroadcastService(s)
        ann = svc.get(announcement_id, lock=True)
        svc.refresh_counts(ann)
        if not retry:
            ann.cursor_telegram_id = max(ann.cursor_telegram_id, cursor)
        ann.updated_at = _now()


async def _send_batch(sender, announcement_id: uuid.UUID, telegram_ids: list[int], text: str) -> bool:
    """Send to each learner and record the outcome IMMEDIATELY. Returns True if the batch must be retried later."""
    from app.administration.broadcast import BroadcastService, announcement_html
    from app.database.session import sync_session

    def record(tg: int, status: str, error: str = "") -> None:
        with sync_session() as s:
            BroadcastService(s).mark(announcement_id, tg, status, error)

    body = announcement_html(text)
    for tg in telegram_ids:
        try:
            result = await sender.send_text(tg, body, escape=False)
        except RetryableError:
            return True                                                   # left 'pending'; picked up again on retry
        except Exception as exc:  # noqa: BLE001 - one learner failing must not stop the rest
            log.error("broadcast_send_failed", extra={"error_type": type(exc).__name__})
            record(tg, "failed", type(exc).__name__)
            continue
        record(tg, "sent" if result.delivered else "unreachable")
    return False


@task("broadcast.reap_stuck")
def reap_stuck(payload: dict) -> None:
    from app.administration.broadcast import BroadcastService
    from app.database.session import sync_session

    now = _now()
    with sync_session() as s:
        stuck = [str(a.id) for a in BroadcastService(s).stuck(now - timedelta(minutes=STUCK_AFTER_MINUTES))]
    for ann_id in stuck:                                                  # a new key each 10-minute bucket: Celery dedupes by task id
        get_queue().enqueue("broadcast.run", {"announcement_id": ann_id},
                            idempotency_key=f"broadcast:{ann_id}:resume:{now:%Y%m%d%H}{now.minute // 10}")
    if stuck:
        log.warning("broadcast_resumed", extra={"count": len(stuck)})


@task("admin.delete_message")
def delete_message(payload: dict) -> None:
    async def work(sender):
        try:
            await sender.bot.delete_message(int(payload["chat_id"]), int(payload["message_id"]))
        except Exception as exc:  # noqa: BLE001 - already deleted or older than 48 h: nothing more to do
            log.info("admin_message_not_deleted", extra={"error_type": type(exc).__name__})
    asyncio.run(_with_runtime("admin", work))
