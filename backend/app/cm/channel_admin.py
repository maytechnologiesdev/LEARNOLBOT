"""Runs a parsed /channel command for an admin identified by Telegram ID. Synchronous (the bot calls it in a thread).
Every action goes through channel_store, so the role check and the audit entry are exactly those of the dashboard."""
from __future__ import annotations

from sqlalchemy import select

from app.cm import channel_commands as cmd
from app.cm import channel_flow as flow
from app.cm import channel_rules as rules
from app.cm import channel_store as cs
from app.cm import store
from app.core.errors import ValidationFailure
from app.database.models.cm_channel_models import CmPost
from app.database.session import sync_session


def role_of(telegram_id: int) -> str | None:
    with sync_session() as s:
        return store.role_for(s, telegram_id=telegram_id)


def _status(s) -> str:
    chat = cs.channel_chat(s)
    cfg = store.effective(s, chat.chat_id)
    counts = cs.channel_counts(s)
    up = cs.upcoming(s, days=2)
    rows = []
    for kind, act in rules.ACTIVITIES.items():
        nxt = next((u for u in up if u["kind"] == kind), None)
        paused = bool(cfg.get("paused")) or bool(cfg.get(act.pause_key))
        clock = cfg.get(act.time_key)
        rows.append({"label": act.label, "time": clock, "when": nxt["date"].strftime("%a %d %b") if nxt else "", "item": nxt["item"] if nxt else "",
                     "state": "paused" if paused else ("off" if not clock else "running"), "status": nxt["status"] if nxt else "",
                     "reasons": nxt["reasons"] if nxt else [], "runway": counts.get(f"runway_{kind}", 0),
                     "flagged": counts.get(f"{kind}_flagged", 0), "unconfirmed": counts.get("messages_unconfirmed", 0)})
    return cmd.status_text(rows)


def _todays_post(s, kind: str) -> CmPost:
    chat = cs.channel_chat(s)
    day = rules.local_today(store.now_utc(), chat.timezone)
    p = s.scalar(select(CmPost).where(CmPost.chat_id == chat.chat_id, CmPost.content_type == kind, CmPost.post_date == day))
    if p is None:
        raise ValidationFailure(f"There is no {kind} post today.")
    return p


def run(telegram_id: int, args: str | None) -> str:
    """The reply (HTML). Raises LookupError if this Telegram ID is not an admin, so the bot can stay silent."""
    actor = f"tg:{telegram_id}"
    try:
        p = cmd.parse(args)
    except cmd.CommandError as exc:
        return f"\u26A0\uFE0F {exc}"
    with sync_session() as s:
        role = store.role_for(s, telegram_id=telegram_id)
        if role is None:
            raise LookupError("not an admin")
        try:
            if p.action == "help":
                return cmd.HELP
            if p.action == "status":
                return _status(s)
            if p.action == "queue":
                kinds = [p.kind] if p.kind else list(cmd.KINDS)
                out = []
                for k in kinds:
                    head = lambda r: cs.head_of_row(k, r)  # noqa: E731
                    fl = [(r.id, head(r)) for r in cs.list_items(s, k, "flagged", limit=10)]
                    ap = [(r.id, head(r)) for r in cs.list_items(s, k, "approved", limit=10) + cs.list_items(s, k, "scheduled", limit=10)]
                    out.append(cmd.queue_text(k, fl, ap))
                return "\n\n".join(out)
            if p.action in ("pause", "resume"):
                still = cs.set_pause(s, actor, role, p.scope, p.action == "pause")
                if p.action == "pause":
                    return f"\u23F8 Paused ({p.scope}). A post already under way finishes its parts."
                return "\u26A0\uFE0F Resumed here, but a higher setting still holds it." if still else f"\u25B6\uFE0F Resumed ({p.scope})."
            if p.action == "publish":
                item_id = p.item_id or cs.next_candidate_id(s, p.kind)
                cs.publish_now(s, actor, role, p.kind, item_id)
                return f"\u2705 Queued: {p.kind} {item_id} goes out within a minute, then the rest of its parts."
            if p.action == "stop":
                cs.stop_post(s, actor, role, _todays_post(s, p.kind).id)
                return "\u23F9 Stopped. Parts already sent stay in the channel."
            if p.action == "retry":
                cs.retry_post(s, actor, role, _todays_post(s, p.kind).id)
                return "\U0001F501 Queued again. The unsent parts go out from the next minute."
            if p.action == "approve":
                cs.approve_item(s, actor, role, p.kind, p.item_id, p.text)
                return f"\u2705 Approved {p.kind} {p.item_id}."
            if p.action == "skip":
                cs.skip_item(s, actor, role, p.kind, p.item_id)
                return f"Skipped {p.kind} {p.item_id}."
        except ValidationFailure as exc:
            s.rollback()
            return f"\u26A0\uFE0F {exc.user_message}"
    return cmd.HELP
