"""N6 admin-bot handlers. Thin (A1): parse -> service -> format. The middleware has already authenticated the update;
every action behind a button is re-checked when it runs, and again by the service."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from app.administration import billing_admin, logs as logs_q, stats as stats_q, user_admin
from app.administration.broadcast import BroadcastService
from app.administration.commands import args_of, parse_logs_args, parse_months, parse_set, parse_setting_value, parse_verify
from app.administration.confirm import clear_flow, drop_confirmation, start_flow, take_confirmation
from app.administration.segments import LEVELS, parse_segment
from app.core.errors import ValidationFailure
from app.core.messaging import escape_html as esc
from app.core.queue import get_queue
from app.core.settings_service import DEFAULTS, SettingsService, get_system_setting
from app.database.models import (Announcement, AdminNotification, DeadLetterJob, Incident)
from app.incidents import format as fmt
from app.incidents import query as incident_q
from app.subscriptions import months, rules
from bots.admin_bot import callbacks as cb
from bots.admin_bot import ops_templates as ot
from bots.admin_bot.ops_actions import Ctx, execute
from bots.admin_bot.ops_common import ask_confirm, kb

ops_router = Router(name="admin_ops")
KEY_SETTINGS = ("free_daily_word_limit", "free_content_cap_level", "separation_of_duties", "activation_max_failed_attempts",
                "activation_code_expiry_hours", "broadcast_batch_size", "incident_critical_affected_users", "ai_enabled")


def _uuid(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise ValidationFailure("That button is out of date.") from None


# ================================================================== menu / help
def _menu(actor):
    rows, row = [], []
    for label, key, need in (("📊 Stats", "stats", "analytics.read"), ("👥 Users", "users", "users.read"),
                             ("💳 Payments", "pending", "users.read"), ("📚 Words", "word", "content.review"),
                             ("📣 Broadcast", "broadcast", "notifications.send"), ("🚨 Incidents", "incidents", "incidents.read"),
                             ("🗒 Logs", "logs", "audit.read"), ("⚙️ System", "system", "settings.read")):
        if actor.can(need):
            row.append((label, cb.build("ad", key)))
            if len(row) == 2:
                rows, row = rows + [row], []
    return kb(rows + ([row] if row else []))


@ops_router.message(Command("admin"))
async def cmd_admin(message: Message, sender, admin_actor):
    await sender.send_text(message.from_user.id, ot.HELP, escape=False, reply_markup=_menu(admin_actor))


@ops_router.message(Command("cancel"))
async def cmd_cancel(message: Message, sender, kv):
    uid = message.from_user.id
    await clear_flow(kv, uid)
    await kv.delete(f"adm:reason:{uid}")
    await sender.send_text(uid, "Cancelled.")


# ================================================================== stats
async def send_stats(uid, sender, session):
    stats = await session.run_sync(stats_q.collect)
    await sender.send_text(uid, ot.stats_text(stats), escape=False)


@ops_router.message(Command("stats"))
async def cmd_stats(message: Message, sender, session):
    await send_stats(message.from_user.id, sender, session)


# ================================================================== users
def _user_kb(card, actor):
    rows = []
    manage = []
    if actor.can("users.manage"):
        manage.append(("✅ Reactivate", cb.build("us", "r", card.telegram_id)) if card.status == "suspended"
                      else ("🚫 Suspend", cb.build("us", "s", card.telegram_id)))
    if actor.is_super:
        manage.append(("⭐ Grant Pro", cb.build("us", "g", card.telegram_id)))
    if manage:
        rows.append(manage)
    rows.append([("🔄 Refresh", cb.build("us", "v", card.telegram_id))])
    return kb(rows)


async def send_card(uid, sender, session, actor, telegram_id: int):
    card = await session.run_sync(lambda s: user_admin.card(s, telegram_id))
    if card is None:
        raise ValidationFailure("No learner with that Telegram ID.")
    await sender.send_text(uid, ot.learner_card(card), escape=False, reply_markup=_user_kb(card, actor))


async def send_users(uid, sender, session, actor, query: str):
    if not query:
        hits = await session.run_sync(user_admin.recent)
        markup = kb([[(f"{h.telegram_id}", cb.build("us", "v", h.telegram_id))] for h in hits]) if hits else None
        return await sender.send_text(uid, ot.learner_list(hits, "Newest learners") + "\n\nSearch: /users 123456789 or /users name",
                                      escape=False, reply_markup=markup)
    hits = await session.run_sync(lambda s: user_admin.find(s, query))
    if len(hits) == 1:
        return await send_card(uid, sender, session, actor, hits[0].telegram_id)
    markup = kb([[(f"{h.telegram_id}", cb.build("us", "v", h.telegram_id))] for h in hits]) if hits else None
    await sender.send_text(uid, ot.learner_list(hits, "Matches"), escape=False, reply_markup=markup)


@ops_router.message(Command("users"))
async def cmd_users(message: Message, sender, session, admin_actor):
    await send_users(message.from_user.id, sender, session, admin_actor, " ".join(args_of(message.text)))


@ops_router.callback_query(F.data.startswith("us:"))
async def on_user(call: CallbackQuery, sender, session, kv, admin_actor):
    await call.answer()
    parts = cb.parse(call.data)
    uid, action = call.from_user.id, parts[1] if len(parts) > 1 else ""
    try:
        tg = int(parts[2])
    except (IndexError, ValueError):
        raise ValidationFailure("That button is out of date.") from None
    if action == "v":
        return await send_card(uid, sender, session, admin_actor, tg)
    if not admin_actor.can("users.manage"):
        raise ValidationFailure("Your role does not include that action.")
    if action == "s":
        await start_flow(kv, uid, "reason", {"for": "suspend", "tg": tg})
        return await sender.send_text(uid, f"Send the reason for suspending {tg} (kept in the audit log), or /cancel.")
    if action == "r":
        return await ask_confirm(sender, kv, uid, "reactivate", {"tg": tg}, f"<b>Reactivate learner {tg}?</b>")
    if action == "g":
        if not admin_actor.is_super:
            raise ValidationFailure("Only the Super Admin can grant Pro.")
        return await sender.send_text(uid, f"How many months of Pro for {tg}?", reply_markup=kb(
            [[(f"{n}", cb.build("us", "m", tg, n)) for n in (1, 3, 6, 12)]]))
    if action == "m":
        months_n = parse_months(parts[3] if len(parts) > 3 else "")
        if not admin_actor.is_super:
            raise ValidationFailure("Only the Super Admin can grant Pro.")
        await start_flow(kv, uid, "reason", {"for": "grant", "tg": tg, "months": months_n})
        return await sender.send_text(uid, f"Send the reason for granting {months_n} month(s) of Pro to {tg}, or /cancel.")
    raise ValidationFailure("That button is out of date.")


# ================================================================== payments: verify / issue / cancel
@ops_router.message(Command("verify"))
async def cmd_verify(message: Message, sender, session, kv, admin_actor):
    uid = message.from_user.id
    today = months.to_lagos(datetime.now(timezone.utc)).date()
    reference, bank_ref, amount, paid_on = parse_verify(message.text or "", today)

    def look(s):
        req = billing_admin.request_by_reference(s, reference)
        # early, friendly feedback from the SAME rules the service will apply
        rules.check_verification(request_status=req.status, expected_kobo=req.amount_kobo, amount_kobo=amount,
                                 paid_on=paid_on, today=today, bank_reference=bank_ref)
        return req.id, req.telegram_id, req.username_snapshot, req.amount_kobo
    req_id, tg, username, expected = await session.run_sync(look)
    await ask_confirm(sender, kv, uid, "verify",
                      {"request_id": str(req_id), "reference": reference, "bank_reference": bank_ref, "amount_kobo": amount,
                       "paid_on": paid_on.isoformat()},
                      ot.verify_confirm(reference=reference, telegram_id=tg, username=username, expected_kobo=expected,
                                        amount_kobo=amount, bank_reference=bank_ref, paid_on=paid_on.isoformat()))


@ops_router.callback_query(F.data.startswith("pv:"))
async def on_verify_help(call: CallbackQuery, sender, session):
    await call.answer()
    req = await session.run_sync(lambda s: billing_admin.request_by_id(s, _uuid(call.data.split(":", 2)[2])))
    await sender.send_text(call.from_user.id, ot.pending_help(req.reference, req.amount_kobo, req.telegram_id, req.username_snapshot),
                           escape=False)


@ops_router.callback_query(F.data.startswith("ci:"))
async def on_issue(call: CallbackQuery, sender, session, kv, admin_actor):
    await call.answer()
    request_id = _uuid(call.data.split(":", 2)[2])
    enforce = bool(await get_system_setting(session, "separation_of_duties"))

    def look(s):
        req = billing_admin.request_by_id(s, request_id)
        pay = billing_admin.payment_for(s, request_id)
        reissue = rules.check_issuance(request_status=req.status, has_payment=pay is not None,
                                       verifier=pay.verified_by if pay else None, issuer=admin_actor, enforce_separation=enforce)
        return req.reference, req.telegram_id, req.username_snapshot, reissue
    reference, tg, username, reissue = await session.run_sync(look)
    await ask_confirm(sender, kv, call.from_user.id, "issue", {"request_id": str(request_id)}, ot.issue_confirm(reference, tg, username, reissue))


@ops_router.callback_query(F.data.startswith("pc:"))
async def on_cancel_request(call: CallbackQuery, sender, session, kv, admin_actor):
    await call.answer()
    req = await session.run_sync(lambda s: billing_admin.request_by_id(s, _uuid(call.data.split(":", 2)[2])))
    if req.status != "pending":
        raise ValidationFailure("Only a request that has not been verified can be cancelled.")
    await start_flow(kv, call.from_user.id, "reason", {"for": "cancel_req", "request_id": str(req.id), "reference": req.reference})
    await sender.send_text(call.from_user.id, f"Send the reason for cancelling {req.reference}, or /cancel.")


# ================================================================== confirmation buttons
@ops_router.callback_query(F.data.startswith("cf:"))
async def on_confirm(call: CallbackQuery, sender, session, kv, admin_actor, actor):
    await call.answer()
    parts = cb.parse(call.data)
    uid = call.from_user.id
    token = parts[2] if len(parts) > 2 else ""
    if call.message is not None:                                        # remove the buttons so they cannot be pressed twice
        try:
            await sender.bot.edit_message_reply_markup(chat_id=uid, message_id=call.message.message_id, reply_markup=None)
        except Exception:  # noqa: BLE001
            pass
    if parts[1] == "n":
        await drop_confirmation(kv, uid, token)
        return await sender.send_text(uid, "Cancelled. Nothing was changed.")
    taken = await take_confirmation(kv, uid, token)
    if taken is None:
        return await sender.send_text(uid, "That confirmation has expired or was already used. Start again.")
    action, data = taken
    await execute(Ctx(session, kv, sender, uid, admin_actor), action, data)


# ================================================================== broadcast
def _segment_kb():
    return kb([[("Everyone", cb.build("bc", "a", "all")), ("Free", cb.build("bc", "a", "free")), ("Pro", cb.build("bc", "a", "pro"))],
               [(f"L{n}", cb.build("bc", "a", f"level:{n}")) for n in LEVELS]])


@ops_router.message(Command("broadcast"))
async def cmd_broadcast(message: Message, sender):
    await sender.send_text(message.from_user.id, "<b>Broadcast</b>: who should receive it? (Suspended and unreachable learners are skipped.)",
                           escape=False, reply_markup=_segment_kb())


async def send_broadcast_menu(uid, sender):
    await sender.send_text(uid, "<b>Broadcast</b>: who should receive it?", escape=False, reply_markup=_segment_kb())


@ops_router.callback_query(F.data.startswith("bc:"))
async def on_broadcast_audience(call: CallbackQuery, sender, session, kv):
    await call.answer()
    segment = parse_segment(call.data.split(":", 2)[2])
    count = await session.run_sync(lambda s: BroadcastService(s).count_recipients(segment))
    if count == 0:
        return await sender.send_text(call.from_user.id, f"There is nobody in {segment.label} to send to.")
    await start_flow(kv, call.from_user.id, "broadcast_text", {"segment": segment.key})
    await sender.send_text(call.from_user.id, f"Sending to {esc(segment.label)} ({count:,} learner(s)). Send the announcement text now, or /cancel.",
                           escape=False)


@ops_router.message(Command("broadcasts"))
async def cmd_broadcasts(message: Message, sender, session):
    rows = await session.run_sync(lambda s: BroadcastService(s).recent())
    active = [a for a in rows if a.status in ("queued", "sending")]
    markup = kb([[(f"Cancel {a.segment}", cb.build("bx", "c", a.id))] for a in active[:4]]) if active else None
    await sender.send_text(message.from_user.id, ot.broadcast_history(rows), escape=False, reply_markup=markup)


@ops_router.callback_query(F.data.startswith("bx:"))
async def on_broadcast_cancel(call: CallbackQuery, sender, kv):
    await call.answer()
    ann_id = _uuid(call.data.split(":", 2)[2])
    await ask_confirm(sender, kv, call.from_user.id, "broadcast_cancel", {"id": str(ann_id)}, "<b>Cancel this broadcast?</b>")


# ================================================================== system
async def _system_info(session, kv) -> dict:
    import asyncio

    def counts(s):
        from sqlalchemy import func, select
        def n(stmt):
            return int(s.scalar(stmt) or 0)
        return {"open_incidents": n(select(func.count()).select_from(Incident).where(Incident.status != "resolved")),
                "dead_letters": n(select(func.count()).select_from(DeadLetterJob).where(DeadLetterJob.replayed_at.is_(None))),
                "unsent_alerts": n(select(func.count()).select_from(AdminNotification).where(AdminNotification.telegram_sent_at.is_(None))),
                "active_broadcasts": n(select(func.count()).select_from(Announcement).where(Announcement.status.in_(("queued", "sending")))),
                "settings": {k: SettingsService(s).get(k) for k in KEY_SETTINGS}, "maintenance": bool(SettingsService(s).get("maintenance_mode"))}
    info = await session.run_sync(counts)
    info["db"] = True                                                    # we just queried it
    try:
        await kv.set("adm:ping", "1", ex=5)
        info["redis"] = await kv.get("adm:ping") == "1"
    except Exception:  # noqa: BLE001
        info["redis"] = False
    try:
        info["queue"] = bool(await asyncio.to_thread(get_queue().ping))
    except Exception:  # noqa: BLE001
        info["queue"] = False
    return info


@ops_router.message(Command("system"))
async def cmd_system(message: Message, sender, session, kv, admin_actor):
    uid = message.from_user.id
    if args_of(message.text)[:1] == ["keys"]:
        def listing(s):
            cfg = SettingsService(s)
            return [(k, cfg.get(k)) for k, (t, _, _) in sorted(DEFAULTS.items()) if t != "json"]
        rows = await session.run_sync(listing)
        return await sender.send_text(uid, "<b>Settings you can change with /set</b>\n" + "\n".join(
            f"{esc(k)} = <code>{esc(v)}</code>" for k, v in rows), escape=False)
    info = await _system_info(session, kv)
    markup = None
    if admin_actor.can("settings.write"):
        markup = kb([[("Turn maintenance OFF" if info["maintenance"] else "Turn maintenance ON", cb.build("sy", "m"))]])
    await sender.send_text(uid, ot.system_text(info), escape=False, reply_markup=markup)


@ops_router.callback_query(F.data.startswith("sy:"))
async def on_system(call: CallbackQuery, sender, session, kv):
    await call.answer()
    current = bool(await get_system_setting(session, "maintenance_mode"))
    await ask_confirm(sender, kv, call.from_user.id, "maintenance", {"value": not current},
                      "<b>Turn maintenance mode " + ("OFF" if current else "ON") + "?</b>\n"
                      + ("Learners can use the bot again." if current else "Every learner will see a maintenance notice until you turn it off."))


@ops_router.message(Command("set"))
async def cmd_set(message: Message, sender, session, kv):
    key, raw = parse_set(message.text or "")
    if key not in DEFAULTS:
        raise ValidationFailure("Unknown setting. See /system keys.")
    value_type = DEFAULTS[key][0]
    value = parse_setting_value(value_type, raw)
    old = await get_system_setting(session, key)
    await ask_confirm(sender, kv, message.from_user.id, "set", {"key": key, "value": value},
                      f"<b>Change {esc(key)}?</b>\nNow: <code>{esc(old)}</code>\nNew: <code>{esc(value)}</code>")


# ================================================================== logs
async def send_logs(uid, sender, session, text: str):
    kind, arg = parse_logs_args(text)
    if kind == "system":
        rows = await session.run_sync(lambda s: logs_q.system_entries(s, level=arg))
        return await sender.send_text(uid, ot.system_log_lines(rows), escape=False)
    if kind == "jobs":
        rows = await session.run_sync(logs_q.dead_letters)
        return await sender.send_text(uid, ot.dead_letter_lines(rows), escape=False)
    rows = await session.run_sync(lambda s: logs_q.audit_entries(s, action_prefix=arg))
    await sender.send_text(uid, ot.audit_lines(rows), escape=False)


@ops_router.message(Command("logs"))
async def cmd_logs(message: Message, sender, session):
    await send_logs(message.from_user.id, sender, session, message.text or "")


# ================================================================== incidents
def _incident_kb(rows):
    return kb([[(f"Open {fmt.incident_ref(r.incident_id)}", cb.build("in", "o", r.incident_id))] for r in rows[:6]]) if rows else None


async def send_incidents(uid, sender, session, actor, ref: str = ""):
    if not ref:
        rows = await session.run_sync(incident_q.open_incidents)
        return await sender.send_text(uid, fmt.incident_list_text(rows), escape=False, reply_markup=_incident_kb(rows))
    row = await session.run_sync(lambda s: incident_q.find_incident(s, ref))
    if row is None:
        raise ValidationFailure("I couldn't find an incident with that reference.")
    markup = None
    if actor.can("incidents.manage"):
        markup = kb([[("🔎 Investigating", cb.build("in", "s", row.incident_id, "investigating")),
                      ("✅ Resolve", cb.build("in", "s", row.incident_id, "resolved"))]])
    await sender.send_text(uid, fmt.incident_detail_text(row), escape=False, reply_markup=markup)


@ops_router.message(Command("incidents"))
async def cmd_incidents(message: Message, sender, session, admin_actor):
    await send_incidents(message.from_user.id, sender, session, admin_actor, (args_of(message.text) or [""])[0])


@ops_router.callback_query(F.data.startswith("in:"))
async def on_incident(call: CallbackQuery, sender, session, kv, admin_actor):
    await call.answer()
    parts = cb.parse(call.data)
    uid = call.from_user.id
    if parts[1] == "o":
        return await send_incidents(uid, sender, session, admin_actor, parts[2])
    if parts[1] == "s" and len(parts) > 3:
        if not admin_actor.can("incidents.manage"):
            raise ValidationFailure("Your role does not include that action.")
        return await ask_confirm(sender, kv, uid, "incident_status", {"id": parts[2], "status": parts[3]},
                                 f"<b>Mark incident {esc(fmt.incident_ref(parts[2]))} as {esc(parts[3])}?</b>")
    raise ValidationFailure("That button is out of date.")


# ================================================================== /vocab menu (one bot: /word is the learner's) and the home-menu buttons
@ops_router.message(Command("vocab"))
async def cmd_word(message: Message, sender, session):
    await send_word_menu(message.from_user.id, sender, session)


async def send_word_menu(uid, sender, session):
    from app.vocabulary.service import VocabularyService

    pending = await session.run_sync(lambda s: VocabularyService(s).pending_count())
    stats = await session.run_sync(stats_q.collect)
    await sender.send_text(uid, f"<b>Vocabulary</b>\n{stats.words_published:,} published · {pending:,} waiting for review\n\n"
                                "/generate <code>count level topic [type]</code>\n/inventory · /publish · send a .csv/.json with caption /import",
                           escape=False, reply_markup=kb([[("📝 Review queue", "rv:n")]]))


@ops_router.callback_query(F.data.startswith("ad:"))
async def on_menu(call: CallbackQuery, sender, session, kv, admin_actor):
    await call.answer()
    key, uid = cb.parse(call.data)[1], call.from_user.id
    need = {"stats": "analytics.read", "users": "users.read", "pending": "users.read", "word": "content.review",
            "broadcast": "notifications.send", "incidents": "incidents.read", "logs": "audit.read", "system": "settings.read"}.get(key)
    if need is None or not admin_actor.can(need):
        raise ValidationFailure("Your role does not include that action.")
    if key == "stats":
        return await send_stats(uid, sender, session)
    if key == "users":
        return await send_users(uid, sender, session, admin_actor, "")
    if key == "word":
        return await send_word_menu(uid, sender, session)
    if key == "broadcast":
        return await send_broadcast_menu(uid, sender)
    if key == "incidents":
        return await send_incidents(uid, sender, session, admin_actor)
    if key == "logs":
        return await send_logs(uid, sender, session, "/logs")
    if key == "pending":
        from bots.admin_bot import billing_handlers as bh
        return await bh.send_pending(uid, sender, session, admin_actor)
    info = await _system_info(session, kv)
    await sender.send_text(uid, ot.system_text(info), escape=False)
