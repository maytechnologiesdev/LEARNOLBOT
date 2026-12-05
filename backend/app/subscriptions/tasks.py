"""N5 background tasks (server: Celery; serverless: /internal/jobs/<n>). Same functions in both modes. All idempotent.

  subscriptions.check_expiries      hourly   mark ended subscriptions expired (Pro entitlements also stop at read time)
  subscriptions.send_expiry_notices hourly   one reminder per 7/3/1-day mark, daytime Lagos only, dedupe key per mark
  admin.push_notifications          every minute  deliver unsent admin notifications to the Super Admin in Telegram
  billing.notify_learner            on demand     short message to a learner (lock reset, admin grant)
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from app.core.logging import get_logger
from app.core.tasks import task

log = get_logger("billing_tasks")
MAX_PUSH_ATTEMPTS = 5


async def _with_runtime(kind: str, work):
    """Fresh Bot per run (asyncio.run per task would otherwise reuse a session bound to a closed loop)."""
    from bots.student_bot.dispatcher import build_runtime            # one bot: the alert goes to the owner through the same bot learners use
    runtime = build_runtime()
    try:
        return await work(runtime.sender)
    finally:
        await runtime.bot.session.close()


@task("subscriptions.check_expiries")
def check_expiries(payload: dict) -> None:
    from app.database.session import sync_session
    from app.subscriptions.service import SubscriptionService

    with sync_session() as s:
        expired = SubscriptionService(s).expire_due()
    if expired:
        log.info("subscriptions_expired", extra={"count": len(expired)})
        from app.core.queue import get_queue
        for tg, sub_id in expired:
            get_queue().enqueue("billing.notify_learner", {"telegram_id": tg, "kind": "expired"}, idempotency_key=f"expired-msg:{sub_id}")


@task("subscriptions.send_expiry_notices")
def send_expiry_notices(payload: dict) -> None:

    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError

    from app.core.queue import get_queue
    from app.core.settings_service import SettingsService
    from app.database.models import Subscription, SubscriptionEvent, User
    from app.database.session import sync_session
    from app.subscriptions import rules
    from app.subscriptions.months import LAGOS

    now = datetime.now(timezone.utc)
    if not 9 <= now.astimezone(LAGOS).hour < 20:       # never at night
        return
    with sync_session() as s:
        days = tuple(int(d) for d in SettingsService(s).get("expiry_notice_days"))
        rows = s.execute(select(Subscription, User.telegram_id).join(User, User.id == Subscription.user_id)
                         .where(Subscription.status == "active", Subscription.expires_at > now, User.is_reachable.is_(True),
                                User.status == "active")).all()
        for sub, tg in rows:
            mark = rules.notice_due(sub.expires_at, now, days)
            if mark is None:
                continue
            key = f"notice:{sub.id}:{mark}:{sub.expires_at:%Y%m%d}"
            try:
                with s.begin_nested():
                    s.add(SubscriptionEvent(subscription_id=sub.id, user_id=sub.user_id, event_type="notice", actor="system",
                                            dedupe_key=key, detail={"days": mark}))
                    s.flush()
            except IntegrityError:
                continue                                  # already sent for this expiry date
            get_queue().enqueue("billing.notify_learner", {"telegram_id": tg, "kind": "notice", "days": mark,
                                                           "expires_at": sub.expires_at.isoformat()}, idempotency_key=key)


@task("billing.notify_learner")
def notify_learner(payload: dict) -> None:
    asyncio.run(_with_runtime("student", lambda sender: _notify(sender, payload)))


async def _notify(sender, payload: dict) -> None:
    from bots.student_bot import upgrade_templates as ut

    kind, tg = payload["kind"], int(payload["telegram_id"])
    expires = datetime.fromisoformat(payload["expires_at"]) if payload.get("expires_at") else None
    text = {"reset": ut.RESET_DONE, "expired": ut.expired(), "notice": ut.expiry_notice(int(payload.get("days", 0)), expires) if expires else None,
            "granted": ut.granted(expires) if expires else None}.get(kind)
    if text:
        await sender.send_text(tg, text, escape=False)


@task("admin.push_notifications")
def push_notifications(payload: dict) -> None:
    from sqlalchemy import select

    from app.core.config import get_settings
    from app.database.models import AdminNotification
    from app.database.session import sync_session

    settings = get_settings()
    if not settings.telegram_student_bot_token:
        return
    now = datetime.now(timezone.utc)
    with sync_session() as s:
        from app.administration.owner import resolve_owner_id

        owner_id = resolve_owner_id(s)                       # the configured ID, else the one bound from OWNER_TELEGRAM_USERNAME
        if owner_id is None:
            return                                           # nobody to tell yet; nothing is counted as an attempt
        rows = list(s.scalars(select(AdminNotification).where(AdminNotification.telegram_sent_at.is_(None),
                                                              AdminNotification.telegram_attempts < MAX_PUSH_ATTEMPTS)
                              .order_by(AdminNotification.created_at).limit(20).with_for_update(skip_locked=True)))
        if not rows:
            return
        items = [(r.id, r.kind, r.title, r.body, r.ref_id) for r in rows]
        results = asyncio.run(_with_runtime("admin", lambda sender: _push(sender, settings, items, owner_id)))
        for r in rows:
            r.telegram_attempts += 1
            if results.get(r.id):
                r.telegram_sent_at = now


async def _push(sender, settings, items, owner_id: int) -> dict:
    from bots.admin_bot import billing_templates as bt
    from bots.admin_bot.billing_handlers import lockout_keyboard

    out = {}
    for nid, kind, title, body, ref_id in items:
        try:
            text = bt.notification_text(kind, title, body, settings.public_base_url)
            markup = lockout_keyboard(ref_id) if kind == "code_limit" and ref_id else None
            if kind == "incident_alert" and ref_id:                       # N6: one tap opens the incident
                from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
                markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Open incident", callback_data=f"in:o:{ref_id}")]])
            res = await sender.send_text(owner_id, text, escape=False, reply_markup=markup)
            out[nid] = bool(res.delivered)
        except Exception as exc:  # noqa: BLE001  one failure must not block the rest; the row is retried
            log.error("admin_push_failed", extra={"error_type": type(exc).__name__})
            out[nid] = False
    return out
