"""Confirmed actions of the admin bot. Each runs ONLY after the admin pressed Confirm on a card, re-checks the permission it
needs, and calls the same service the website uses (rules and audit entries are identical). Thin: parse -> service -> text."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from app.activation.service import ActivationService
from app.administration import billing_admin, user_admin
from app.administration.broadcast import BroadcastService
from app.core.errors import ValidationFailure
from app.core.messaging import escape_html as esc
from app.core.queue import get_queue
from app.core.settings_service import SettingsService
from app.incidents import admin as incident_admin
from app.payments.service import PaymentService
from app.subscriptions import rules
from app.subscriptions.codes import display_code
from app.subscriptions.service import SubscriptionService
from bots.admin_bot import ops_templates as ot
from bots.admin_bot.ops_common import kb

ACTION_PERMISSIONS = {
    "verify": "payments.verify", "cancel_req": "payments.verify", "issue": "codes.issue",
    "suspend": "users.manage", "reactivate": "users.manage", "grant": "users.manage",
    "broadcast": "notifications.send", "broadcast_cancel": "notifications.send",
    "maintenance": "settings.write", "set": "settings.write", "incident_status": "incidents.manage",
}


@dataclass
class Ctx:
    session: object              # AsyncSession
    kv: object
    sender: object
    admin_id: int
    actor: rules.Actor


async def _sync(ctx: Ctx, fn):
    return await ctx.session.run_sync(fn)


async def _say(ctx: Ctx, text: str, markup=None):
    return await ctx.sender.send_text(ctx.admin_id, text, escape=False, reply_markup=markup)


async def execute(ctx: Ctx, action: str, data: dict) -> None:
    need = ACTION_PERMISSIONS.get(action)
    if need is None or not ctx.actor.can(need):
        raise ValidationFailure("Your role does not include that action.")
    await _ACTIONS[action](ctx, data)


async def _verify(ctx: Ctx, d: dict) -> None:
    await _sync(ctx, lambda s: PaymentService(s).verify(
        ctx.actor, uuid.UUID(d["request_id"]), bank_reference=d["bank_reference"], amount_kobo=int(d["amount_kobo"]),
        paid_on=date.fromisoformat(d["paid_on"])))
    await _say(ctx, f"✅ Payment verified for <b>{d['reference']}</b>. Now issue the activation code.",
               kb([[("🔑 Issue code", f"ci:i:{d['request_id']}")]]))


async def _cancel_req(ctx: Ctx, d: dict) -> None:
    await _sync(ctx, lambda s: PaymentService(s).cancel(ctx.actor, uuid.UUID(d["request_id"]), d["reason"]))
    await _say(ctx, "Request cancelled.")


async def _issue(ctx: Ctx, d: dict) -> None:
    request_id = uuid.UUID(d["request_id"])

    def work(s):
        issued = ActivationService(s).issue(ctx.actor, request_id)
        req = billing_admin.request_by_id(s, request_id)
        return issued, req.reference, req.telegram_id, int(SettingsService(s).get("admin_code_message_ttl_minutes"))
    issued, reference, telegram_id, ttl = await _sync(ctx, work)
    await ctx.session.commit()                      # the code must exist in the database BEFORE anyone sees it
    sent = await _say(ctx, ot.code_message(reference, telegram_id, display_code(issued.plaintext), issued.expires_at, issued.reissued, ttl))
    for message_id in sent.message_ids:             # the message holding the code removes itself (payload holds no secret)
        get_queue().enqueue("admin.delete_message", {"chat_id": ctx.admin_id, "message_id": message_id},
                            run_at=datetime.now(timezone.utc) + timedelta(minutes=ttl), idempotency_key=f"delmsg:{ctx.admin_id}:{message_id}")


async def _suspend(ctx: Ctx, d: dict) -> None:
    await _sync(ctx, lambda s: user_admin.suspend(s, ctx.actor, int(d["tg"]), d["reason"]))
    await _say(ctx, f"Learner {d['tg']} is suspended. They will see a notice and receive nothing else.")


async def _reactivate(ctx: Ctx, d: dict) -> None:
    await _sync(ctx, lambda s: user_admin.reactivate(s, ctx.actor, int(d["tg"]), d.get("reason") or "reactivated by admin"))
    await _say(ctx, f"Learner {d['tg']} is active again.")


async def _grant(ctx: Ctx, d: dict) -> None:
    sub = await _sync(ctx, lambda s: SubscriptionService(s).manual_grant(ctx.actor, int(d["tg"]), int(d["months"]), d["reason"]))
    await ctx.session.commit()
    expires = sub.expires_at
    get_queue().enqueue("billing.notify_learner", {"telegram_id": int(d["tg"]), "kind": "granted", "expires_at": expires.isoformat()},
                        idempotency_key=f"grant:{d['tg']}:{expires:%Y%m%d%H%M%S}")
    await _say(ctx, f"Pro granted to {d['tg']} until {ot.format_expiry(expires)}. The learner has been told.")


async def _broadcast(ctx: Ctx, d: dict) -> None:
    ann = await _sync(ctx, lambda s: BroadcastService(s).create(ctx.actor, d["segment"], d["text"]))
    await ctx.session.commit()                      # the row must exist before a worker looks for it
    get_queue().enqueue("broadcast.run", {"announcement_id": str(ann.id)}, idempotency_key=f"broadcast:{ann.id}:start")
    await _say(ctx, f"📣 Broadcast queued for {ann.recipients_total:,} learner(s). You will get a message when it finishes. "
                    "Progress: /broadcasts")


async def _broadcast_cancel(ctx: Ctx, d: dict) -> None:
    await _sync(ctx, lambda s: BroadcastService(s).cancel(ctx.actor, uuid.UUID(d["id"])))
    await _say(ctx, "Broadcast cancelled. Messages already sent cannot be recalled.")


async def _maintenance(ctx: Ctx, d: dict) -> None:
    await _sync(ctx, lambda s: SettingsService(s).set("maintenance_mode", bool(d["value"]), ctx.actor.id))
    await _say(ctx, "🛠 Maintenance mode is ON. Learners see a notice." if d["value"] else "Maintenance mode is off.")


async def _set(ctx: Ctx, d: dict) -> None:
    await _sync(ctx, lambda s: SettingsService(s).set(d["key"], d["value"], ctx.actor.id))
    await _say(ctx, f"Saved: {esc(d['key'])} = <code>{esc(d['value'])}</code>")


async def _incident_status(ctx: Ctx, d: dict) -> None:
    await _sync(ctx, lambda s: incident_admin.set_status(s, ctx.actor, uuid.UUID(d["id"]), d["status"]))
    await _say(ctx, f"Incident marked {d['status']}.")


_ACTIONS = {"verify": _verify, "cancel_req": _cancel_req, "issue": _issue, "suspend": _suspend, "reactivate": _reactivate,
            "grant": _grant, "broadcast": _broadcast, "broadcast_cancel": _broadcast_cancel, "maintenance": _maintenance,
            "set": _set, "incident_status": _incident_status}
