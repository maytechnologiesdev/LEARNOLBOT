"""N6 admin-bot messages (HTML). Pure functions; every dynamic value is escaped; no codes in lists, no secrets, no tracebacks."""
from __future__ import annotations

from app.core.messaging import escape_html as esc
from app.subscriptions.money import format_naira
from app.subscriptions.months import format_date, format_expiry

HELP = (
    "<b>MAY LEARNOL admin</b> (you are the owner or an administrator; learners never see this)\n\n"
    "/stats: users, revenue, words, quizzes, incidents\n"
    "/users <code>[id or @name]</code>: find a learner, suspend, reactivate, grant Pro\n"
    "/pending: open payment requests (verify, issue code, cancel)\n"
    "/verify <code>ref bankref amount [date]</code>: record a bank payment\n"
    "/subscriptions /codes /locked: Pro learners, codes, locked learners\n"
    "/vocab: vocabulary menu (/review /generate /inventory /publish /import)\n"
    "/channel: the channel and group module (<code>/channel help</code>)\n"
    "/broadcast: announce to everyone, Free, Pro or one level\n"
    "/broadcasts: recent announcements and delivery results\n"
    "/system: health, maintenance mode. /set <code>key value</code> changes a setting\n"
    "/logs <code>[audit|system|jobs]</code>: recent activity\n"
    "/incidents <code>[INC-ref]</code>: open incidents. /errors: recent learner errors\n"
    "/cancel: stop what you were doing")


def _pct(x) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def stats_text(s) -> str:
    return "\n".join([
        "<b>MAY LEARNOL stats</b>",
        f"👥 Learners: {s.learners:,} (+{s.new_7d:,} this week)",
        f"🟢 Active: {s.active_today:,} today · {s.active_7d:,} in 7 days",
        f"⭐ Pro: {s.pro:,} · Free: {s.free:,}",
        f"🚫 Suspended: {s.suspended:,} · Unreachable: {s.unreachable:,}",
        f"💰 Revenue: {format_naira(s.revenue_month_kobo)} this month · {format_naira(s.revenue_total_kobo)} in total",
        f"🧾 Payments: {s.payments_awaiting_check} awaiting check · {s.payments_awaiting_code} awaiting code",
        f"📚 Words: {s.words_published:,} published · {s.words_pending_approval:,} pending approval",
        f"📨 Words delivered: {s.words_delivered_today:,} today · {s.words_delivered_total:,} in total",
        f"📝 Quizzes: {s.quizzes_today:,} today · {s.quizzes_7d:,} in 7 days · accuracy {_pct(s.accuracy_7d)} (7 days)",
        f"🚨 Incidents: {s.open_incidents} open ({s.critical_incidents} critical)"])


def _who(username, tg) -> str:
    return f"@{esc(username)} ({tg})" if username else f"ID {tg}"


def learner_list(hits, title: str) -> str:
    if not hits:
        return "No learner found. Search by Telegram ID or part of a username."
    return f"<b>{esc(title)}</b>\n" + "\n".join(f"{_who(h.username, h.telegram_id)}" + (" · suspended" if h.status == "suspended" else "") for h in hits)


def learner_card(c) -> str:
    level = "not placed yet" if c.level is None else f"Level {c.level}" + (" (provisional)" if c.level_provisional else "")
    lines = [f"<b>{_who(c.username, c.telegram_id)}</b>",
             f"Status: {esc(c.status)}" + ("" if c.reachable else " · cannot be messaged (blocked the bot)"),
             f"Joined: {esc(format_date(c.joined_at))}", f"Level: {esc(level)} · {c.level_changes} level record(s)",
             f"Words: {c.words_learned} learned · {c.words_mastered} mastered · {c.quizzes_done} quizzes done",
             f"Streak: {c.streak} (best {c.longest_streak}) · last active {esc(c.last_active or 'never')}",
             "Plan: " + (f"Pro until {esc(format_expiry(c.pro_until))}" if c.pro_until else "Free")]
    if c.open_request:
        lines.append(f"Open request: {esc(c.open_request)}")
    if c.locked:
        lines.append("🔒 Locked by the activation-code limit")
    if c.recent_events:
        lines.append("Recent plan events: " + esc("; ".join(c.recent_events)))
    return "\n".join(lines)


def verify_confirm(*, reference, telegram_id, username, expected_kobo, amount_kobo, bank_reference, paid_on) -> str:
    return (f"<b>Verify payment {esc(reference)}</b>\nLearner: {_who(username, telegram_id)}\nPrice: {format_naira(expected_kobo)}\n"
            f"Amount received: {format_naira(amount_kobo)}\nBank reference: <code>{esc(bank_reference)}</code>\nPaid on: {esc(paid_on)}\n\n"
            "Check these against your bank record. A bank reference can only be used once.")


def issue_confirm(reference, telegram_id, username, reissue: bool) -> str:
    extra = "\n⚠️ This REVOKES the code issued before." if reissue else ""
    return (f"<b>{'Reissue' if reissue else 'Issue'} activation code for {esc(reference)}</b>\nLearner: {_who(username, telegram_id)}{extra}\n"
            "The code is shown once, in this chat, and the message deletes itself.")


def code_message(reference, telegram_id, display_code, expires_at, reissued: bool, ttl_minutes: int) -> str:
    return (f"🔑 <b>Activation code for {esc(reference)}</b> (learner {telegram_id})\n<code>{esc(display_code)}</code>\n"
            f"Valid until {esc(format_expiry(expires_at))}. {'Reissued: the old code no longer works. ' if reissued else ''}"
            f"Send it to the learner yourself. It is NOT stored and cannot be shown again; this message deletes itself in {ttl_minutes} minutes. "
            "If you lose it, reissue.")


def pending_help(reference, amount_kobo, telegram_id, username) -> str:
    return (f"To verify <b>{esc(reference)}</b> ({format_naira(amount_kobo)}, {_who(username, telegram_id)}) send:\n"
            f"<code>/verify {esc(reference)} BANKREF {amount_kobo // 100}</code>\n"
            "Replace BANKREF with the reference exactly as on your bank record and the amount with what you received.")


def broadcast_preview(label: str, count: int, body_html: str) -> str:
    return f"<b>Broadcast to {esc(label)}</b> ({count:,} learner(s))\n\nPreview:\n{body_html}"


def broadcast_history(rows) -> str:
    if not rows:
        return "No broadcasts yet."
    out = ["<b>Recent broadcasts</b>"]
    for a in rows:
        out.append(f"{esc(format_expiry(a.created_at))} · {esc(a.segment)} · <b>{esc(a.status)}</b>\n"
                   f"   sent {a.sent_count}/{a.recipients_total} · unreachable {a.unreachable_count} · failed {a.failed_count}")
    return "\n".join(out)


def system_text(info: dict) -> str:
    def ok(v):
        return "✅" if v else "❌"

    lines = ["<b>System</b>", f"Maintenance mode: {'🛠 ON (learners see a notice)' if info['maintenance'] else 'off'}",
             f"Database {ok(info['db'])} · Redis {ok(info['redis'])} · Queue {ok(info['queue'])}",
             f"Open incidents: {info['open_incidents']} · Dead-letter jobs: {info['dead_letters']}",
             f"Alerts waiting to send: {info['unsent_alerts']} · Broadcasts running: {info['active_broadcasts']}"]
    for k, v in info.get("settings", {}).items():
        lines.append(f"• {esc(k)} = <code>{esc(v)}</code>")
    lines.append("\nChange one: /set key value · all keys: /system keys")
    return "\n".join(lines)


def audit_lines(rows) -> str:
    if not rows:
        return "No audit entries."
    return "<b>Audit log</b> (newest first)\n" + "\n".join(
        f"{esc(format_expiry(r.occurred_at))} · {esc(r.actor)} · <code>{esc(r.action)}</code> · {esc((r.target or '-')[:40])}" for r in rows)


def system_log_lines(rows) -> str:
    if not rows:
        return "No warnings or errors have been logged."
    return "<b>Warnings and errors</b> (newest first)\n" + "\n".join(
        f"{esc(format_expiry(r.logged_at))} · {esc(r.level)} · {esc(r.logger)}: {esc(r.message[:160])}" for r in rows)


def dead_letter_lines(rows) -> str:
    if not rows:
        return "No failed jobs."
    return "<b>Failed background jobs</b>\n" + "\n".join(
        f"{esc(format_expiry(r.created_at))} · <code>{esc(r.task_name)}</code> · tries {r.attempts}"
        + (" · replayed" if r.replayed_at else "") + f"\n   {esc(r.error[:120])}" for r in rows)
