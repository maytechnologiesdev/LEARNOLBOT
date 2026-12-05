"""Phase 2 flow: a group connects, is checked, is welcomed once, and is stopped when the bot is removed or demoted.

Like channel_flow.py this holds DECISIONS and ORDER only. It talks to a `GroupRepo` (SQL in group_store.py, memory in the
tests) and a gateway (aiogram in cm/gateway.py, a fake in the tests), and never imports SQLAlchemy or aiogram.

What happens when Telegram says the bot's own membership changed (a `my_chat_member` update):

    removed  -> chat status 'removed', not ready, alert (group_removed). Automation stops: the job gate closes.
    joined   -> register the group with defaults (once), welcome (once), preflight, ask the group's admins for any missing right
    changed  -> preflight again (the bot was promoted, demoted, or had a right switched on or off)

and every hour a keyed job re-runs the preflight for each connected group, so a change whose update never reached us
(the webhook was down) is still found. The preflight is the only thing that opens or closes the gate:

    ok       -> ready, open alerts for the group are resolved
    not ok   -> not ready, an alert, one polite message in the group per distinct problem

The welcome is claimed BEFORE it is sent (one atomic update, welcome_sent false -> true), so a repeated membership update,
a restart or a second worker cannot send a second one. If Telegram certainly did not take it, the claim is given back so
a retry can send it; if it may have arrived, it is NOT sent again (an admin can resend it from the Groups page).
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from app.cm import group_rules as rules
from app.cm.channel_flow import classify
from app.cm.jobs import Job, make_key

KIND_PREFLIGHT, KIND_WELCOME = "group.preflight", "group.welcome"
MEMBERSHIP_GROUP_TYPES = rules.GROUP_TYPES


@dataclass(frozen=True)
class GroupInfo:
    chat_id: int
    type: str
    title: str
    username: str | None
    status: str                       # active | removed | disconnected
    timezone: str | None
    active: bool                      # group management switched on
    welcome_enabled: bool
    welcome_text: str | None
    welcome_sent: bool
    restriction_enabled: bool
    ready: bool
    state: str                        # ok | removed | not_admin | missing_permissions | no_messages | unknown
    missing: tuple[str, ...] = ()
    request_key: str | None = None


class GroupRepo(Protocol):
    def group(self, chat_id: int) -> GroupInfo | None: ...
    def connected_groups(self) -> list[GroupInfo]: ...                       # status active AND management active
    def register(self, ev: rules.MembershipEvent, active: bool, now: datetime) -> GroupInfo: ...
    def refresh_identity(self, chat_id: int, title: str, username: str | None) -> None: ...
    def set_chat_status(self, chat_id: int, status: str) -> None: ...
    def set_state(self, chat_id: int, *, ready: bool, state: str, missing: tuple[str, ...], bot_status: str, now: datetime) -> None: ...
    def set_request_key(self, chat_id: int, key: str | None) -> None: ...
    def claim_welcome(self, chat_id: int, force: bool) -> bool: ...
    def release_welcome(self, chat_id: int) -> None: ...
    def is_admin_user(self, telegram_id: int | None) -> bool: ...
    def settings(self, chat_id: int | None, now: datetime) -> dict[str, Any]: ...
    def enqueue(self, key: str, job_kind: str, payload: dict, chat_id: int, run_at: datetime) -> bool: ...
    def log(self, chat_id: int | None, event: str, detail: dict | None = None) -> None: ...
    def audit(self, actor: str, action: str, target: str, before: dict | None, after: dict | None) -> None: ...
    def alert(self, severity: str, type_: str, chat_id: int | None, message: str) -> None: ...
    def resolve_alerts(self, types: list[str], chat_id: int | None, note: str) -> None: ...


class Gateway(Protocol):
    async def send_text(self, chat_id: int, text: str) -> int: ...
    async def group_rights(self, chat_id: int) -> rules.GroupRights: ...
    async def webhook_info(self) -> dict: ...


def _name(g: GroupInfo) -> str:
    return f"{g.title or 'the group'} ({g.chat_id})"


# ------------------------------------------------------------------ a membership update
async def on_membership(repo: GroupRepo, gw: Gateway, ev: rules.MembershipEvent, now: datetime) -> str:
    """Handle one my_chat_member update about the bot. Returns what happened (for logs and tests). Safe to run twice."""
    if ev.chat_type not in MEMBERSHIP_GROUP_TYPES:
        return "ignored"
    what = rules.classify_membership(ev.old_status, ev.new_status)
    g = repo.group(ev.chat_id)

    if what == "removed":
        if g is None:
            return "ignored"                      # the bot was never connected here: nothing to stop
        if g.status != "disconnected":
            repo.set_chat_status(g.chat_id, "removed")
        repo.set_state(g.chat_id, ready=False, state="removed", missing=(), bot_status=ev.new_status, now=now)
        repo.log(g.chat_id, "group.removed", {"status": ev.new_status, "by": ev.actor_id})
        repo.audit("system", "cm.group.removed", f"chat:{g.chat_id}", {"status": g.status}, {"status": "removed", "by": ev.actor_id})
        repo.alert(rules.alert_severity(g.active), rules.ALERT_TYPES["removed"], g.chat_id,
                   f"The bot was removed from {_name(g)}. Automation for this group has stopped. Add the bot again and make it an admin.")
        return "removed"

    created = False
    if g is None:
        cfg = repo.settings(None, now)
        by_admin = repo.is_admin_user(ev.actor_id)
        active = by_admin or bool(cfg.get("group.activate_any_adder"))
        g = repo.register(ev, active, now)
        created = True
        repo.log(g.chat_id, "group.registered", {"active": active, "added_by": ev.actor_id, "by_admin": by_admin})
        repo.audit(f"tg:{ev.actor_id}" if ev.actor_id else "system", "cm.group.register", f"chat:{g.chat_id}", None,
                   {"type": g.type, "title": g.title, "active": active})
        if not active:
            repo.alert("info", "group_awaiting_activation", g.chat_id,
                       f"The bot was added to {_name(g)} by someone who is not an admin here. It is registered but switched off: "
                       "open the Groups page and activate it if you want it.")
    else:
        if g.status == "disconnected":
            repo.log(g.chat_id, "group.join_ignored", {"reason": "disconnected"})
            return "ignored"                      # an admin disconnected it on purpose; only an admin reconnects it
        repo.refresh_identity(g.chat_id, ev.title, ev.username)
        if g.status == "removed":
            repo.set_chat_status(g.chat_id, "active")
            repo.log(g.chat_id, "group.rejoined", {"by": ev.actor_id})
        g = repo.group(g.chat_id) or g

    if what == "joined" and g.active:
        await send_welcome(repo, gw, g, now, force=False, actor="system")
    await preflight(repo, gw, g.chat_id, now, announce=True)
    return "registered" if created else what


# ------------------------------------------------------------------ welcome (once)
async def send_welcome(repo: GroupRepo, gw: Gateway, g: GroupInfo, now: datetime, *, force: bool, actor: str) -> str:
    """'sent' | 'disabled' | 'already_sent' | 'failed' | 'unconfirmed' | 'inactive'. `force` is an admin resending."""
    if g.status != "active":
        return "inactive"
    if not force and not g.active:
        return "inactive"                         # a group nobody activated gets no welcome until someone does
    if not force and not g.welcome_enabled:
        repo.log(g.chat_id, "group.welcome_skipped", {"reason": "welcomes are switched off"})
        return "disabled"
    if not repo.claim_welcome(g.chat_id, force):
        repo.log(g.chat_id, "group.welcome_skipped", {"reason": "already sent"})
        return "already_sent"
    try:
        message_id = await gw.send_text(g.chat_id, rules.welcome_text(g.welcome_text))
    except Exception as exc:  # noqa: BLE001
        how = classify(exc)
        if how in ("rejected", "retry_after"):    # certainly not sent: give the claim back so it can be sent later
            repo.release_welcome(g.chat_id)
            repo.alert("warning", "group_welcome_failed", g.chat_id,
                       f"The welcome message could not be sent to {_name(g)} ({type(exc).__name__}). Check the bot may post there, then use 'Send welcome' on the Groups page.")
            repo.log(g.chat_id, "group.welcome_failed", {"error": type(exc).__name__})
            return "failed"
        repo.alert("info", "group_welcome_unconfirmed", g.chat_id,
                   f"The welcome message to {_name(g)} may or may not have arrived. It was not sent again. Check the group; use 'Send welcome' to send it once more.")
        repo.log(g.chat_id, "group.welcome_unconfirmed", {"error": type(exc).__name__})
        return "unconfirmed"
    repo.resolve_alerts(["group_welcome_failed", "group_welcome_unconfirmed"], g.chat_id, "Resolved automatically: the welcome was sent.")
    repo.log(g.chat_id, "group.welcome_sent", {"message_id": message_id, "forced": force})
    repo.audit(actor, "cm.group.welcome", f"chat:{g.chat_id}", None, {"message_id": message_id, "forced": force})
    return "sent"


# ------------------------------------------------------------------ the preflight
async def preflight(repo: GroupRepo, gw: Gateway, chat_id: int, now: datetime, *, announce: bool) -> rules.Verdict | None:
    """Check the bot's own rights in the group, update the gate, raise or resolve alerts. `announce` allows ONE message in
    the group asking its admins for a missing right (never for the same problem twice). None = Telegram could not be asked."""
    g = repo.group(chat_id)
    if g is None or g.status == "disconnected":
        return None
    await _check_webhook(repo, gw, now)
    try:
        rights = await gw.group_rights(chat_id)
    except Exception as exc:  # noqa: BLE001  a network problem is not an answer: leave the gate as it is
        repo.alert("warning", "group_check_failed", chat_id,
                   f"The bot could not ask Telegram about {_name(g)} ({type(exc).__name__}). The gate is unchanged. It will try again.")
        return None
    repo.resolve_alerts(["group_check_failed"], chat_id, "Resolved automatically: Telegram answered.")
    verdict = rules.evaluate(rights, g.restriction_enabled)
    repo.set_state(chat_id, ready=verdict.ready, state=verdict.state, missing=verdict.missing, bot_status=rights.status, now=now)

    if verdict.state == "removed":
        if g.status != "removed":
            repo.set_chat_status(chat_id, "removed")
    elif g.status == "removed":
        repo.set_chat_status(chat_id, "active")       # the bot is back (the join update was missed)

    if verdict.ready:
        stale = [t for t in rules.ALL_GROUP_ALERTS]
        repo.resolve_alerts(stale, chat_id, "Resolved automatically: the preflight passed.")
        if g.request_key:
            repo.set_request_key(chat_id, None)
        if not g.ready:
            repo.log(chat_id, "group.preflight_passed", {"bot_status": rights.status})
        return verdict

    typ = rules.ALERT_TYPES[verdict.state]
    repo.resolve_alerts([t for t in rules.ALL_GROUP_ALERTS if t != typ], chat_id, "Superseded by a newer finding.")
    repo.alert(rules.alert_severity(g.active), typ, chat_id, f"{_name(g)}: {verdict.detail} Automation for this group is stopped until the preflight passes.")
    if g.ready or g.state != verdict.state:
        repo.log(chat_id, "group.preflight_failed", {"state": verdict.state, "missing": list(verdict.missing)})
    if announce and g.active and verdict.state in ("not_admin", "missing_permissions"):
        key = rules.request_key(verdict.state, verdict.missing)
        if g.request_key != key:
            try:
                await gw.send_text(chat_id, rules.permission_request_text(verdict.state, verdict.missing))
                repo.set_request_key(chat_id, key)
                repo.log(chat_id, "group.permission_request_sent", {"state": verdict.state, "missing": list(verdict.missing)})
            except Exception as exc:  # noqa: BLE001  the bot may not be allowed to speak here; the alert already says what is wrong
                repo.log(chat_id, "group.permission_request_failed", {"error": type(exc).__name__})
    return verdict


async def _check_webhook(repo: GroupRepo, gw: Gateway, now: datetime) -> None:
    """If the webhook was registered before Phase 2 it does not deliver my_chat_member, so no join or removal would ever
    arrive. That is a silent failure, so it is an alert with the fix in it."""
    try:
        wh = await gw.webhook_info()
    except Exception:  # noqa: BLE001
        return
    if not wh.get("url"):
        return                                   # polling (development): nothing to check
    missing = rules.missing_updates(wh.get("allowed_updates"))
    if missing:
        repo.alert("critical", "webhook_missing_updates", None,
                   "Telegram is not sending " + " and ".join(missing) + " updates to the bot, so " + " and ".join(rules.UPDATE_MEANING.get(m, m) for m in missing) + " cannot be seen. "
                   "Run `python -m bots.set_webhook` once on the server to register the webhook again.")
    else:
        repo.resolve_alerts(["webhook_missing_updates"], None, "Resolved automatically: the webhook delivers membership updates.")


# ------------------------------------------------------------------ the planner (hourly preflight)
def plan(repo: GroupRepo, now: datetime) -> dict[str, int]:
    """Queue this hour's preflight for every connected group. One key per group per hour, so running it every minute is safe."""
    queued = 0
    for g in repo.connected_groups():
        key = make_key(g.chat_id, now.date(), f"group.check.{now:%H}")
        if repo.enqueue(key, KIND_PREFLIGHT, {}, g.chat_id, now):
            queued += 1
    return {"queued": queued}


def enqueue_check_now(repo: GroupRepo, chat_id: int, now: datetime) -> bool:
    return repo.enqueue(make_key(chat_id, now.date(), f"group.check.{now:%H%M}"), KIND_PREFLIGHT, {}, chat_id, now)


def enqueue_welcome(repo: GroupRepo, chat_id: int, now: datetime, force: bool) -> bool:
    step = f"group.welcome.{now:%H%M%S}" if force else "group.welcome"
    return repo.enqueue(make_key(chat_id, now.date(), step), KIND_WELCOME, {"force": force}, chat_id, now)


# ------------------------------------------------------------------ handlers for the job runner
def make_handlers(repo_cm: Callable[[], Any], gw: Gateway, now_fn: Callable[[], datetime]) -> dict[str, Callable[[Job], Awaitable[None]]]:
    async def pre(job: Job) -> None:
        with repo_cm() as repo:
            await preflight(repo, gw, job.chat_id, now_fn(), announce=True)

    async def welcome(job: Job) -> None:
        with repo_cm() as repo:
            g = repo.group(job.chat_id)
            if g is None:
                return
            force = bool(job.payload.get("force"))
            result = await send_welcome(repo, gw, g, now_fn(), force=force, actor=str(job.payload.get("actor") or "system"))
            if result == "failed":
                raise RuntimeError("the welcome message was refused by Telegram")     # so the engine retries it, then dead-letters it

    return {KIND_PREFLIGHT: pre, KIND_WELCOME: welcome}


def job_gate(group_of: Callable[[int], GroupInfo | None]) -> Callable[[Job], str | None]:
    """The reason a job must NOT run, or None. Wired into jobs.run_due, so every later phase is stopped for a removed,
    disconnected, switched-off or not-ready group without having to remember to check."""
    def gate(job: Job) -> str | None:
        if job.chat_id is None or job.kind in rules.GATE_EXEMPT_KINDS:
            return None
        g = group_of(job.chat_id)
        if g is None:
            return None
        return rules.automation_gate(g.type, g.status, g.active, g.ready)
    return gate
