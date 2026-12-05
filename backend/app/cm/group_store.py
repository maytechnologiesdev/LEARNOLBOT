"""SQL side of Phase 2: the flow's repository, the Groups page operations, and the numbers for the Overview.

Every dashboard operation checks the role (app/cm/roles.py) and writes an audit entry, exactly like channel_store.py.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.administration.audit import audit
from app.cm import channel_store as cs
from app.cm import group_flow as flow
from app.cm import group_rules as rules
from app.cm import roles, store
from app.cm import settings_layers as layers
from app.core.errors import ValidationFailure
from app.database.models import CmAlert, CmChat, CmGroupSettings, CmJob, CmPermissionBackup
from app.database.session import sync_session

GROUP_TYPES = rules.GROUP_TYPES

# The per-group settings the Groups page edits, in the order of the daily programme. They are the chat's own rows in
# cm_settings (the Phase 0 layers), so the scheduler reads them exactly as it reads every other setting.
GROUP_SETTING_KEYS = rules.GROUP_SETTING_KEYS
_KEYS = {k for k, _ in GROUP_SETTING_KEYS}


def _info(chat: CmChat, gs: CmGroupSettings) -> flow.GroupInfo:
    return flow.GroupInfo(chat.chat_id, chat.type, chat.title, chat.username, chat.status, chat.timezone, gs.active, gs.welcome_enabled,
                          gs.welcome_text, chat.welcome_sent, gs.restriction_enabled, gs.ready, gs.state, tuple(gs.missing or ()), gs.request_key)


# ================================================================ the flow's repository
class SqlGroupRepo(cs.SqlRepo):
    """group_flow.GroupRepo on a session. Inherits enqueue, log, audit, alert, resolve_alerts and settings from the
    channel repository, so alerts, the audit log and keyed jobs behave identically. Every method ends its transaction."""

    def _row(self, chat_id: int, create: bool = True):
        chat = self.s.get(CmChat, chat_id)
        if chat is None or chat.type not in GROUP_TYPES:
            return None, None
        gs = self.s.get(CmGroupSettings, chat_id)
        if gs is None and create:
            self.s.execute(pg_insert(CmGroupSettings).values(chat_id=chat_id, missing=[]).on_conflict_do_nothing(index_elements=[CmGroupSettings.chat_id]))
            gs = self.s.get(CmGroupSettings, chat_id)
        return chat, gs

    def group(self, chat_id):
        chat, gs = self._row(chat_id)
        out = _info(chat, gs) if chat is not None else None
        self.s.commit()
        return out

    def connected_groups(self):
        rows = self.s.execute(select(CmChat, CmGroupSettings).join(CmGroupSettings, CmGroupSettings.chat_id == CmChat.chat_id)
                              .where(CmChat.type.in_(GROUP_TYPES), CmChat.status == "active", CmGroupSettings.active.is_(True))).all()
        out = [_info(c, g) for c, g in rows]
        self.s.commit()
        return out

    def register(self, ev, active, now):
        self.s.execute(pg_insert(CmChat).values(chat_id=ev.chat_id, type=ev.chat_type, username=ev.username, title=ev.title[:200], status="active",
                                                timezone=None, created_at=now).on_conflict_do_nothing(index_elements=[CmChat.chat_id]))
        self.s.execute(pg_insert(CmGroupSettings).values(chat_id=ev.chat_id, active=active, missing=[], added_by=ev.actor_id, updated_at=now)
                       .on_conflict_do_nothing(index_elements=[CmGroupSettings.chat_id]))
        self.s.commit()
        return self.group(ev.chat_id)

    def refresh_identity(self, chat_id, title, username):
        self.s.execute(update(CmChat).where(CmChat.chat_id == chat_id).values(title=(title or "")[:200], username=username))
        self.s.commit()

    def set_chat_status(self, chat_id, status):
        self.s.execute(update(CmChat).where(CmChat.chat_id == chat_id).values(status=status))
        self.s.commit()

    def set_state(self, chat_id, *, ready, state, missing, bot_status, now):
        self._row(chat_id)
        self.s.execute(update(CmGroupSettings).where(CmGroupSettings.chat_id == chat_id).values(
            ready=ready, state=state, missing=list(missing), bot_status=bot_status[:14], checked_at=now, updated_at=now))
        self.s.commit()

    def set_request_key(self, chat_id, key):
        self.s.execute(update(CmGroupSettings).where(CmGroupSettings.chat_id == chat_id).values(request_key=key))
        self.s.commit()

    def claim_welcome(self, chat_id, force):
        """One atomic update: only the caller that flips welcome_sent from false to true may send. A repeated update, a
        restart or a second worker finds it already true. An admin's explicit resend (force) always claims."""
        cond = [CmChat.chat_id == chat_id] + ([] if force else [CmChat.welcome_sent.is_(False)])
        n = self.s.execute(update(CmChat).where(*cond).values(welcome_sent=True)).rowcount or 0
        self.s.commit()
        return n > 0

    def release_welcome(self, chat_id):
        self.s.execute(update(CmChat).where(CmChat.chat_id == chat_id).values(welcome_sent=False))
        self.s.commit()

    def is_admin_user(self, telegram_id):
        ok = telegram_id is not None and store.role_for(self.s, telegram_id=telegram_id) is not None
        self.s.commit()
        return ok


@contextmanager
def repo_session():
    with sync_session() as s:
        yield SqlGroupRepo(s)


def group_lookup(chat_id: int):
    """For the job gate: the group's current state, read fresh for each job."""
    with repo_session() as repo:
        return repo.group(chat_id)


def seed_group_settings(session) -> None:
    """The group of section 0 is registered by seed_chats; give it a settings row (management on). Idempotent."""
    for chat in session.scalars(select(CmChat).where(CmChat.type.in_(GROUP_TYPES))):
        session.execute(pg_insert(CmGroupSettings).values(chat_id=chat.chat_id, missing=[]).on_conflict_do_nothing(index_elements=[CmGroupSettings.chat_id]))


def handle_membership_sync(ev: rules.MembershipEvent) -> str:
    """Run in a worker thread by the bot handler: its own event loop, its own Telegram connection, its own DB session."""
    from app.cm.gateway import open_gateway

    async def go():
        async with open_gateway() as gw:
            with repo_session() as repo:
                return await flow.on_membership(repo, gw, ev, store.now_utc())
    return asyncio.run(go())


def check_now_sync(chat_id: int) -> str:
    """The Groups page's 'Check now': a live preflight in the web process (needs the bot token there too)."""
    from app.cm.gateway import open_gateway

    async def go():
        async with open_gateway() as gw:
            with repo_session() as repo:
                v = await flow.preflight(repo, gw, chat_id, store.now_utc(), announce=False)
                return "Telegram could not be asked." if v is None else (v.detail or "The bot has everything it needs.")
    return asyncio.run(go())


# ================================================================ reading (Groups page)
def list_groups(session) -> list[dict]:
    rows = session.execute(select(CmChat, CmGroupSettings).outerjoin(CmGroupSettings, CmGroupSettings.chat_id == CmChat.chat_id)
                           .where(CmChat.type.in_(GROUP_TYPES)).order_by(CmChat.created_at)).all()
    out = []
    for chat, gs in rows:
        active = gs.active if gs else True
        ready = gs.ready if gs else False
        gate = rules.automation_gate(chat.type, chat.status, active, ready)
        out.append({"chat": chat, "gs": gs, "gate": gate, "health": _health(chat, active, ready, gs)})
    return out


def _health(chat, active, ready, gs) -> str:
    if chat.status == "disconnected":
        return "disconnected"
    if chat.status == "removed":
        return "red"
    if not active:
        return "off"
    if not ready:
        return "red" if gs is not None and gs.state not in ("unknown",) else "amber"
    return "green"


def get_group(session, chat_id: int) -> dict | None:
    chat = session.get(CmChat, chat_id)
    if chat is None or chat.type not in GROUP_TYPES:
        return None
    repo = SqlGroupRepo(session)
    repo._row(chat_id)
    gs = session.get(CmGroupSettings, chat_id)
    cfg = store.effective(session, chat_id)
    rows = store.all_rows(session)
    mine = {(r.key, r.is_override): r for r in rows if r.scope == str(chat_id)}
    glob = {r.key for r in rows if r.scope == "global" and not r.is_override}
    settings = []
    for key, label in GROUP_SETTING_KEYS:
        source = "group override" if (key, True) in mine else "this group" if (key, False) in mine else "global" if key in glob else "default"
        settings.append({"key": key, "label": label, "value": cfg.get(key), "source": source})
    open_alerts = list(session.scalars(select(CmAlert).where(CmAlert.chat_id == chat_id, CmAlert.status != "resolved").order_by(CmAlert.last_seen_at.desc())))
    locked = session.scalar(select(func.count()).select_from(CmPermissionBackup).where(CmPermissionBackup.chat_id == chat_id, CmPermissionBackup.restored_at.is_(None))) or 0
    gate = rules.automation_gate(chat.type, chat.status, gs.active, gs.ready)
    return {"chat": chat, "gs": gs, "gate": gate, "settings": settings, "alerts": open_alerts, "locked": bool(locked),
            "welcome": rules.welcome_text(gs.welcome_text), "welcome_is_default": not gs.welcome_text,
            "schedule_problems": rules.schedule_problems(cfg), "required": [rules.RIGHTS[k] for k in rules.required_rights(gs.restriction_enabled)]}


def group_counts(session) -> dict[str, int]:
    def n(*cond):
        return session.scalar(select(func.count()).select_from(CmChat).outerjoin(CmGroupSettings, CmGroupSettings.chat_id == CmChat.chat_id)
                              .where(CmChat.type.in_(GROUP_TYPES), *cond)) or 0
    return {"groups_total": n(),
            "groups_removed": n(CmChat.status == "removed"),
            "groups_not_ready": n(CmChat.status == "active", func.coalesce(CmGroupSettings.active, True).is_(True), func.coalesce(CmGroupSettings.ready, False).is_(False),
                                  func.coalesce(CmGroupSettings.state, "unknown") != "unknown"),
            "groups_unchecked": n(CmChat.status == "active", func.coalesce(CmGroupSettings.active, True).is_(True), func.coalesce(CmGroupSettings.state, "unknown") == "unknown"),
            "groups_off": n(CmChat.status == "active", CmGroupSettings.active.is_(False)),
            "groups_disconnected": n(CmChat.status == "disconnected")}


# ================================================================ dashboard operations
def _need(role: str, capability: str) -> None:
    roles.require(role, capability)


def _group(session, chat_id: int):
    chat = session.get(CmChat, chat_id, with_for_update=True)
    if chat is None or chat.type not in GROUP_TYPES:
        raise ValidationFailure("That group is not registered.")
    SqlGroupRepo(session)._row(chat_id)
    return chat, session.get(CmGroupSettings, chat_id, with_for_update=True)


def set_active(session, actor: str, role: str, chat_id: int, on: bool) -> None:
    _need(role, "group.manage")
    chat, gs = _group(session, chat_id)
    if chat.status == "disconnected":
        raise ValidationFailure("This group is disconnected. Reconnect it first.")
    if gs.active == on:
        raise ValidationFailure("It is already " + ("on." if on else "off."))
    gs.active, gs.updated_at = on, store.now_utc()
    audit(session, actor, "cm.group.activate" if on else "cm.group.deactivate", f"chat:{chat_id}", {"active": not on}, {"active": on})
    store.log_activity(session, chat_id, "group.activated" if on else "group.deactivated", {"by": actor})
    if on:
        now = store.now_utc()
        flow.enqueue_check_now(_Enq(session), chat_id, now)
        flow.enqueue_welcome(_Enq(session), chat_id, now, force=False)      # sends only if welcomes are on and none was sent yet
        for t in ("group_awaiting_activation",):
            _resolve(session, [t], chat_id, f"Activated by {actor}.")


class _Enq:
    """Just enough of GroupRepo for flow.enqueue_* inside a dashboard transaction (committed by the caller's session)."""
    def __init__(self, session):
        self.s = session

    def enqueue(self, key, job_kind, payload, chat_id, run_at):
        _, created = store.SqlJobStore(self.s).enqueue(key, job_kind, payload, chat_id, run_at)
        return created


def _resolve(session, types: list[str], chat_id: int, note: str) -> None:
    now = store.now_utc()
    for a in session.scalars(select(CmAlert).where(CmAlert.type.in_(types), CmAlert.chat_id == chat_id, CmAlert.status != "resolved")):
        a.status, a.resolved_at = "resolved", now
        a.notes = (a.notes + "\n" if a.notes else "") + f"{now:%Y-%m-%d %H:%M} {note}"


def disconnect(session, actor: str, role: str, chat_id: int) -> int:
    """Stop all of the group's automation: status 'disconnected' closes the job gate, and every job still waiting is
    cancelled. Refused while the group is locked, so a disconnect can never leave learners unable to write."""
    _need(role, "group.manage")
    chat, gs = _group(session, chat_id)
    if chat.status == "disconnected":
        raise ValidationFailure("This group is already disconnected.")
    if session.scalar(select(func.count()).select_from(CmPermissionBackup).where(CmPermissionBackup.chat_id == chat_id, CmPermissionBackup.restored_at.is_(None))):
        raise ValidationFailure("The group is locked right now. Unlock it first, then disconnect it.")
    before = {"status": chat.status, "active": gs.active}
    chat.status, gs.ready, gs.state, gs.updated_at = "disconnected", False, "unknown", store.now_utc()
    n = session.execute(update(CmJob).where(CmJob.chat_id == chat_id, CmJob.status.in_(("pending", "retry")))
                        .values(status="cancelled", last_error=f"Cancelled: the group was disconnected by {actor}.", locked_at=None)).rowcount or 0
    _resolve(session, list(rules.ALL_GROUP_ALERTS) + ["group_awaiting_activation", "group_check_failed", "group_welcome_failed", "group_welcome_unconfirmed"],
             chat_id, f"Closed: the group was disconnected by {actor}.")
    audit(session, actor, "cm.group.disconnect", f"chat:{chat_id}", before, {"status": "disconnected", "jobs_cancelled": n})
    store.log_activity(session, chat_id, "group.disconnected", {"by": actor, "jobs_cancelled": n})
    return n


def reconnect(session, actor: str, role: str, chat_id: int) -> None:
    _need(role, "group.manage")
    chat, gs = _group(session, chat_id)
    if chat.status != "disconnected":
        raise ValidationFailure("This group is not disconnected.")
    chat.status, gs.ready, gs.state, gs.updated_at = "active", False, "unknown", store.now_utc()
    audit(session, actor, "cm.group.reconnect", f"chat:{chat_id}", {"status": "disconnected"}, {"status": "active"})
    store.log_activity(session, chat_id, "group.reconnected", {"by": actor})
    flow.enqueue_check_now(_Enq(session), chat_id, store.now_utc())         # the gate stays shut until this check passes


def set_welcome_enabled(session, actor: str, role: str, chat_id: int, on: bool) -> None:
    _need(role, "group.manage")
    _, gs = _group(session, chat_id)
    before = gs.welcome_enabled
    gs.welcome_enabled, gs.updated_at = on, store.now_utc()
    audit(session, actor, "cm.group.welcome_enabled", f"chat:{chat_id}", {"welcome_enabled": before}, {"welcome_enabled": on})


def set_welcome_text(session, actor: str, role: str, chat_id: int, text: str) -> None:
    """Empty text puts the default back. Anything else must pass validate_welcome (including the analysis notice)."""
    _need(role, "content.manage")
    _, gs = _group(session, chat_id)
    try:
        new = rules.validate_welcome(text) if (text or "").strip() else None
    except ValueError as exc:
        raise ValidationFailure(str(exc)) from None
    before = gs.welcome_text
    gs.welcome_text, gs.updated_at = new, store.now_utc()
    audit(session, actor, "cm.group.welcome_text", f"chat:{chat_id}", {"text": before}, {"text": new})


def send_welcome_now(session, actor: str, role: str, chat_id: int) -> None:
    """Queue a resend (the worker sends it within a minute). Explicit, so it ignores 'already sent'."""
    _need(role, "group.manage")
    chat, gs = _group(session, chat_id)
    if chat.status != "active":
        raise ValidationFailure("The bot is not connected to this group.")
    now = store.now_utc()
    store.SqlJobStore(session).enqueue(f"{chat_id}:{now:%Y-%m-%d}:group.welcome.{now:%H%M%S}", flow.KIND_WELCOME,
                                       {"force": True, "actor": actor}, chat_id, now)
    audit(session, actor, "cm.group.welcome_queued", f"chat:{chat_id}", None, {"force": True})


def set_restriction(session, actor: str, role: str, chat_id: int, on: bool) -> None:
    _need(role, "group.manage")
    chat, gs = _group(session, chat_id)
    before = gs.restriction_enabled
    gs.restriction_enabled, gs.updated_at = on, store.now_utc()
    audit(session, actor, "cm.group.restriction", f"chat:{chat_id}", {"restriction_enabled": before}, {"restriction_enabled": on})
    if chat.status == "active":
        flow.enqueue_check_now(_Enq(session), chat_id, store.now_utc())     # the rights the bot needs just changed


def queue_check(session, actor: str, role: str, chat_id: int) -> None:
    _need(role, "group.manage")
    chat, _ = _group(session, chat_id)
    if chat.status == "disconnected":
        raise ValidationFailure("Reconnect the group first.")
    flow.enqueue_check_now(_Enq(session), chat_id, store.now_utc())
    audit(session, actor, "cm.group.check_now", str(chat_id), None, {"queued": True})              # Phase 9: an admin pressing Check now is an admin action


def set_group_setting(session, actor: str, role: str, chat_id: int, key: str, raw: Any, override: bool = False) -> Any:
    """One per-group setting (schedule time, threshold, table). Saved as the chat's own row, then the daily order
    (review, reminder, class) is checked on the result; if it is wrong nothing is saved."""
    if key not in _KEYS:
        raise ValidationFailure("That is not a per-group setting.")
    _group(session, chat_id)
    value = store.set_setting(session, actor, role, key, raw, chat_id, override)
    _check_order(session, chat_id)
    return value


def clear_group_setting(session, actor: str, role: str, chat_id: int, key: str, override: bool = False) -> None:
    if key not in _KEYS:
        raise ValidationFailure("That is not a per-group setting.")
    _group(session, chat_id)
    store.clear_setting(session, actor, role, key, chat_id, override)
    session.flush()
    _check_order(session, chat_id)


def _check_order(session, chat_id: int) -> None:
    session.flush()
    problems = rules.schedule_problems(store.effective(session, chat_id))
    if problems:
        raise ValidationFailure(" ".join(problems) + " Nothing was changed.")      # the caller's transaction rolls back
