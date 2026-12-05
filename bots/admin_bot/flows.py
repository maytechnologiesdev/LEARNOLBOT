"""Plain-text replies inside a multi-step admin flow (a reason, an announcement text). State lives in the KV store (A3)."""
from __future__ import annotations

from app.administration.broadcast import BroadcastService, announcement_html
from app.administration.confirm import clear_flow, get_flow
from app.administration.segments import parse_segment, validate_text
from app.core.errors import ValidationFailure
from app.core.messaging import escape_html as esc
from bots.admin_bot import ops_templates as ot
from bots.admin_bot.ops_common import ask_confirm


async def handle_text(text: str, admin_id: int, sender, session, kv, admin_actor) -> bool:
    """True when the text belonged to a flow (and was handled)."""
    flow = await get_flow(kv, admin_id)
    if flow is None:
        return False
    kind, data = flow
    if kind == "reason":
        reason = text.strip()
        if len(reason) < 3:
            await sender.send_text(admin_id, "Please give a short reason (at least 3 characters), or /cancel.")
            return True
        await clear_flow(kv, admin_id)
        what = data["for"]
        if what == "suspend":
            need = "users.manage"
            if not admin_actor.can(need):
                raise ValidationFailure("Your role does not include that action.")
            await ask_confirm(sender, kv, admin_id, "suspend", {"tg": data["tg"], "reason": reason},
                              f"<b>Suspend learner {data['tg']}?</b>\nReason: {esc(reason)}\nThey will see a notice and receive nothing else.")
        elif what == "grant":
            if not admin_actor.is_super:
                raise ValidationFailure("Only the Super Admin can grant Pro.")
            await ask_confirm(sender, kv, admin_id, "grant", {"tg": data["tg"], "months": data["months"], "reason": reason},
                              f"<b>Grant {data['months']} month(s) of Pro to {data['tg']}?</b>\nReason: {esc(reason)}")
        elif what == "cancel_req":
            if not admin_actor.can("payments.verify"):
                raise ValidationFailure("Your role does not include that action.")
            await ask_confirm(sender, kv, admin_id, "cancel_req", {"request_id": data["request_id"], "reason": reason},
                              f"<b>Cancel payment request {esc(data['reference'])}?</b>\nReason: {esc(reason)}")
        else:
            raise ValidationFailure("That step is out of date. Start again.")
        return True
    if kind == "broadcast_text":
        if not admin_actor.can("notifications.send"):
            raise ValidationFailure("Your role does not include that action.")
        cfg_max = await session.run_sync(lambda s: BroadcastService(s).max_chars())
        try:
            body = validate_text(text, cfg_max)
        except ValidationFailure as exc:
            await sender.send_text(admin_id, exc.user_message + " Send it again, or /cancel.")
            return True
        segment = parse_segment(data["segment"])
        count = await session.run_sync(lambda s: BroadcastService(s).count_recipients(segment))
        if count == 0:
            await clear_flow(kv, admin_id)
            await sender.send_text(admin_id, f"There is nobody in {segment.label} to send to.")
            return True
        await clear_flow(kv, admin_id)
        await ask_confirm(sender, kv, admin_id, "broadcast", {"segment": segment.key, "text": body},
                          ot.broadcast_preview(segment.label, count, announcement_html(body)))
        return True
    await clear_flow(kv, admin_id)
    return False
