"""Phase 1 posting flow: the planner, the preflight, and the staged post (start -> part 1 -> part 2 ...).

This module holds the DECISIONS and the ORDER OF STEPS. It never imports SQLAlchemy or aiogram: it talks to a `Repo`
(SQL in channel_store.SqlRepo, in memory in the tests) and a gateway (aiogram in cm/gateway.py, a fake in the tests).
That is what lets the whole post state machine, including a crash between two steps, be tested without a database.

How a post runs (each box is a keyed job, so a retry or a restart cannot post twice):

    planner (every minute) --queues--> {chat}:{date}:word.pre    at post time - 60 minutes   (preflight)
                                       {chat}:{date}:word.start  at post time               (picks the item, sends part 1)
    start  --queues-->                 {chat}:{date}:word.p2     at max(planned time, part 1 + gap)
    p2     --queues-->                 {chat}:{date}:word.p3     ... and so on to the last part

Every Telegram message has its own row and its own key, `{chat}:{date}:{kind}.p{part}.{piece}`, and the row is how the
bot keeps track of it:

    pending --claim--> sending --Telegram accepted--> sent (with the message ID)

A message is never sent twice. Telegram offers no idempotency key of its own, so this is done on our side: if the bot
loses track (a crash or restart after the send started but before 'sent' was written), the message is found still in
'sending'. It is then NOT sent again: it is marked 'unconfirmed' (treated as delivered), a warning alert says so, and the
CONTINUATION goes out as normal, i.e. the rest of that long message and every later part. Only a message that Telegram
certainly did not take (refused, rate-limited, no connection) is tried again. An admin can confirm or resend an
unconfirmed message from the post's page.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Protocol

from app.cm import channel_content as cc
from app.cm import channel_posts as posts
from app.cm import channel_rules as rules
from app.cm.constants import MAX_RETRIES
from app.cm.jobs import Job, make_key
from app.cm.settings_layers import valid_timezone

KIND_PREFLIGHT, KIND_START, KIND_PART = "channel.preflight", "channel.start", "channel.part"
PIECE_PAUSE_SECONDS = 1.0


class FlowError(Exception):
    """A refusal with a message that is safe to show an admin."""


class ChannelBlocked(Exception):
    """The activity cannot run right now (for example the bot may not post). Raised inside a job so it is retried."""


@dataclass(frozen=True)
class ChatInfo:
    chat_id: int
    type: str
    status: str
    timezone: str | None
    username: str | None = None


@dataclass(frozen=True)
class ItemView:
    id: int
    kind: str
    label: str
    key: str
    status: str
    scheduled_for: date | None
    content: dict
    audio: str | None = None


@dataclass(frozen=True)
class PostInfo:
    id: int
    chat_id: int
    kind: str
    content_id: int
    day: date
    mode: str
    status: str                       # running | completed | failed | stopped
    started_at: datetime
    parts_total: int
    sent_parts: int
    delays: dict[int, int] = field(default_factory=dict)       # part_no -> seconds to wait before it


@dataclass(frozen=True)
class PieceInfo:
    id: int
    part_no: int
    piece_no: int
    kind: str                         # text | audio | poll
    text: str
    payload: dict
    status: str                       # pending | sending | sent | skipped | cancelled


@dataclass(frozen=True)
class BotRights:
    status: str                       # ok | not_admin | cannot_post | unknown
    detail: str = ""


class Repo(Protocol):
    def channels(self) -> list[ChatInfo]: ...
    def chat(self, chat_id: int) -> ChatInfo | None: ...
    def settings(self, chat_id: int, now: datetime) -> dict[str, Any]: ...
    def load_items(self, kind: str) -> list[ItemView]: ...
    def count_flagged(self, kind: str) -> int: ...
    def load_uses(self, kind: str) -> list[rules.Use]: ...
    def post_for(self, chat_id: int, kind: str, day: date) -> PostInfo | None: ...
    def post(self, post_id: int) -> PostInfo | None: ...
    def create_post(self, chat_id: int, kind: str, day: date, now: datetime, item: ItemView,
                    plan: list[posts.PartPlan], mode: str, actor: str) -> int | None: ...
    def pieces(self, post_id: int, part_no: int) -> list[PieceInfo]: ...
    def next_part(self, post_id: int) -> int | None: ...
    def claim(self, piece_id: int) -> bool: ...
    def mark(self, piece_id: int, status: str, *, message_id: int | None = None, error: str = "", now: datetime | None = None) -> None: ...
    def remember_audio(self, kind: str, content_id: int, file_id: str) -> None: ...
    def mark_published(self, kind: str, content_id: int, day: date, now: datetime) -> None: ...
    def complete_post(self, post_id: int, now: datetime) -> None: ...
    def fail_post(self, post_id: int, error: str, now: datetime) -> None: ...
    def enqueue(self, key: str, job_kind: str, payload: dict, chat_id: int, run_at: datetime) -> bool: ...
    def reschedule(self, key: str, run_at: datetime) -> bool: ...
    def log(self, chat_id: int | None, event: str, detail: dict | None = None) -> None: ...
    def audit(self, actor: str, action: str, target: str, before: dict | None, after: dict | None) -> None: ...
    def alert(self, severity: str, type_: str, chat_id: int | None, message: str) -> None: ...
    def resolve_alerts(self, types: list[str], chat_id: int, note: str) -> None: ...
    def record_preflight(self, chat_id: int, kind: str, day: date, status: str, checks: list[rules.Check], now: datetime) -> None: ...


class Gateway(Protocol):
    async def send_text(self, chat_id: int, text: str) -> int: ...
    async def send_audio(self, chat_id: int, audio: str, caption: str | None) -> tuple[int, str | None]: ...
    async def send_poll(self, chat_id: int, question: str, options: list[str], correct_option_id: int, explanation: str) -> int: ...
    async def bot_rights(self, chat_id: int) -> BotRights: ...
    async def webhook_info(self) -> dict: ...


# ------------------------------------------------------------------ errors
from app.cm.send_errors import classify  # noqa: E402,F401  (Phase 9: moved to send_errors so the pacer and the job engine read errors the same way)


# ------------------------------------------------------------------ choosing the item
@dataclass(frozen=True)
class Choice:
    item: ItemView | None
    skipped: tuple[tuple[int, str], ...] = ()


def choose_item(kind: str, day: date, items: list[ItemView], uses: list[rules.Use], repetition_days: int,
                only_id: int | None = None) -> Choice:
    """The first usable item for `day`. Every candidate is re-checked NOW (content rules and repetition), so an item that
    was approved before a rule changed, or before a twin of it was posted, is skipped with a reason, never posted."""
    by_id = {i.id: i for i in items}
    cands = rules.order_candidates(day, [rules.Candidate(i.id, i.status, i.scheduled_for) for i in items])
    if only_id is not None:
        cands = [c for c in cands if c.item_id == only_id] or ([rules.Candidate(only_id, by_id[only_id].status, by_id[only_id].scheduled_for)]
                                                              if only_id in by_id else [])
    skipped: list[tuple[int, str]] = []
    for c in cands:
        it = by_id[c.item_id]
        report = cc.check(kind, it.content, bool(it.audio))
        if report.blocking:
            skipped.append((it.id, "it has problems that stop it being posted: " + "; ".join(report.blocking[:3])))
            continue
        rep = rules.repetition_check(it.key, it.id, day, uses, repetition_days)
        if rep.blocked:
            skipped.append((it.id, rep.reason))
            continue
        return Choice(it, tuple(skipped))
    return Choice(None, tuple(skipped))


def _is_paused(cfg: dict, act: rules.Activity) -> bool:
    return bool(cfg.get("paused")) or bool(cfg.get(act.pause_key))


# ------------------------------------------------------------------ the planner
def plan(repo: Repo, now: datetime) -> dict[str, int]:
    """Queue (or re-time) the preflight and start jobs for today and tomorrow. Safe to run every minute: keys make it
    idempotent, and a job that has not started yet follows an edited posting time."""
    queued = retimed = 0
    for chat in repo.channels():
        if not valid_timezone(chat.timezone):
            continue
        cfg = repo.settings(chat.chat_id, now)
        for kind, act in rules.ACTIVITIES.items():
            clock = cfg.get(act.time_key)
            if not clock:
                continue                                              # an empty time means the activity is off
            for day in rules.plan_days(now, chat.timezone):
                post_at = rules.post_instant(day, clock, chat.timezone)
                if now > post_at + timedelta(minutes=int(cfg["channel.post_catchup_minutes"]) + 60):
                    continue                                          # far too late to be today's post: do not queue it
                payload = {"kind": kind, "date": day.isoformat()}
                jobs = [(KIND_START, f"{kind}.start", post_at)]
                if now < post_at:
                    jobs.insert(0, (KIND_PREFLIGHT, f"{kind}.pre", post_at - timedelta(minutes=int(cfg["preflight_lead_minutes"]))))
                for job_kind, step, run_at in jobs:
                    key = make_key(chat.chat_id, day, step)
                    if repo.enqueue(key, job_kind, payload, chat.chat_id, run_at):
                        queued += 1
                    elif repo.reschedule(key, run_at):
                        retimed += 1
    return {"queued": queued, "retimed": retimed}


# ------------------------------------------------------------------ publish now (a manual start)
def publish_now(repo: Repo, chat_id: int, kind: str, item_id: int, now: datetime, actor: str) -> str:
    """Check, then queue a manual start for today. Returns the job key. Raises FlowError with an admin-readable reason."""
    chat = repo.chat(chat_id)
    if chat is None or chat.status != "active":
        raise FlowError("The channel is not active.")
    if not valid_timezone(chat.timezone):
        raise FlowError("Set the channel's timezone first.")
    day = rules.local_today(now, chat.timezone)
    existing = repo.post_for(chat_id, kind, day)
    if existing and not (existing.status == "failed" and existing.sent_parts == 0):
        raise FlowError(f"Today's {rules.ACTIVITIES[kind].label} has already been {'posted' if existing.status != 'failed' else 'started'}. "
                        "Use Retry on its history page, or schedule this item for another day.")
    cfg = repo.settings(chat_id, now)
    ch = choose_item(kind, day, repo.load_items(kind), repo.load_uses(kind), int(cfg["repetition_days"]), only_id=item_id)
    if ch.item is None:
        why = ch.skipped[0][1] if ch.skipped else "it is not approved"
        raise FlowError(f"This item cannot be published: {why}.")
    key = make_key(chat_id, day, f"{kind}.now{item_id}.{int(now.timestamp())}")
    repo.enqueue(key, KIND_START, {"kind": kind, "date": day.isoformat(), "manual": True, "item_id": item_id, "actor": actor}, chat_id, now)
    repo.audit(actor, "cm.channel.publish_now", f"{kind}:{item_id}", None, {"date": day.isoformat(), "job": key})
    return key


# ------------------------------------------------------------------ start
async def run_start(repo: Repo, gw: Gateway, job: Job, now: datetime,
                    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
    p = job.payload
    kind, chat_id, day = p["kind"], job.chat_id, date.fromisoformat(p["date"])
    manual, only_id, actor = bool(p.get("manual")), p.get("item_id"), p.get("actor") or "bot"
    act = rules.ACTIVITIES[kind]
    chat = repo.chat(chat_id)
    if chat is None or chat.status != "active" or not valid_timezone(chat.timezone):
        repo.log(chat_id, "post.skipped_chat_not_ready", {"kind": kind, "date": day.isoformat()})
        return
    cfg = repo.settings(chat_id, now)

    existing = repo.post_for(chat_id, kind, day)
    if existing and existing.status == "running":                     # this job ran before and was cut off: carry on
        await _resume(repo, gw, existing, now, sleep)
        return
    if existing and not (manual and existing.status == "failed" and existing.sent_parts == 0):
        repo.log(chat_id, "post.skipped_already_posted", {"kind": kind, "date": day.isoformat(), "post": existing.id})
        return

    if not manual:
        clock = cfg.get(act.time_key)
        if not clock:
            repo.log(chat_id, "post.skipped_off", {"kind": kind})
            return
        if _is_paused(cfg, act):
            repo.log(chat_id, "post.skipped_paused", {"kind": kind, "date": day.isoformat()})
            return
        post_at = rules.post_instant(day, clock, chat.timezone)
        if rules.timing(now, post_at, int(cfg["channel.post_catchup_minutes"])) == "missed":
            msg = (f"{act.label} for {day:%d %B %Y} was not posted: it was due at {clock} and the catch-up window "
                   f"of {cfg['channel.post_catchup_minutes']} minutes has passed.")
            repo.alert("critical", f"{kind}_missed", chat_id, msg)
            repo.log(chat_id, "post.missed", {"kind": kind, "date": day.isoformat()})
            repo.audit("bot", "cm.post.missed", f"chat:{chat_id}", None, {"kind": kind, "date": day.isoformat()})
            return

    rights = await gw.bot_rights(chat_id)                             # live, not the hour-old preflight
    if rights.status != "ok":
        repo.alert("critical", f"{kind}_bot_cannot_post", chat_id, f"{act.label} could not start: {_rights_text(rights)}")
        raise ChannelBlocked(_rights_text(rights))

    gap = int(cfg["post_part_gap_seconds"])
    ch = choose_item(kind, day, repo.load_items(kind), repo.load_uses(kind), int(cfg["repetition_days"]), only_id)
    for item_id, why in ch.skipped:
        repo.log(chat_id, "post.candidate_skipped", {"kind": kind, "item": item_id, "reason": why})
    if ch.item is None:
        detail = ("; ".join(f"item {i}: {w}" for i, w in ch.skipped[:3]) if ch.skipped else "nothing is approved")
        repo.alert("critical", f"{kind}_content_missing", chat_id, f"{act.label} for {day:%d %B %Y} was not posted: {detail}.")
        repo.log(chat_id, "post.skipped_no_content", {"kind": kind, "date": day.isoformat()})
        repo.audit("bot", "cm.post.no_content", f"chat:{chat_id}", None, {"kind": kind, "date": day.isoformat()})
        return
    plan_ = posts.build_parts(kind, ch.item.content, gap, ch.item.audio)
    post_id = repo.create_post(chat_id, kind, day, now, ch.item, plan_, "manual" if manual else "auto", actor)
    if post_id is None:                                               # another worker created today's post first
        repo.log(chat_id, "post.skipped_already_posted", {"kind": kind, "date": day.isoformat()})
        return
    repo.audit(actor if manual else "bot", "cm.post.start", f"{kind}:{ch.item.id}", None,
               {"chat": chat_id, "date": day.isoformat(), "parts": posts.parts_total(plan_), "mode": "manual" if manual else "auto"})
    repo.log(chat_id, "post.started", {"kind": kind, "item": ch.item.id, "label": ch.item.label, "post": post_id})
    await _resume(repo, gw, repo.post(post_id), now, sleep)


def _rights_text(r: BotRights) -> str:
    return {"not_admin": "the bot is not an admin of the channel", "cannot_post": "the bot may not post messages in the channel",
            "unknown": "Telegram could not be reached to check the bot's rights"}.get(r.status, r.status) + (f" ({r.detail})" if r.detail else "")


async def _resume(repo: Repo, gw: Gateway, post: PostInfo, now: datetime, sleep) -> None:
    """From the start job: send part 1 now if it is not out yet, otherwise make sure the next part is queued."""
    nxt = repo.next_part(post.id)
    if nxt is None:
        await _finish_part(repo, post, post.parts_total, now)
        return
    if nxt == 1:
        await _send_part(repo, gw, post, 1, now, sleep)
        await _finish_part(repo, post, 1, now)
    else:
        await _finish_part(repo, post, nxt - 1, now)


# ------------------------------------------------------------------ one part
async def run_part(repo: Repo, gw: Gateway, job: Job, now: datetime,
                   sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
    post = repo.post(int(job.payload["post_id"]))
    part_no = int(job.payload["part_no"])
    if post is None or post.status != "running":
        return                                                        # stopped, failed or finished: nothing to send
    await _send_part(repo, gw, post, part_no, now, sleep)
    await _finish_part(repo, post, part_no, now)


async def _send_part(repo: Repo, gw: Gateway, post: PostInfo, part_no: int, now: datetime, sleep) -> None:
    pieces = repo.pieces(post.id, part_no)
    todo = [p for p in pieces if p.status not in ("sent", "skipped", "cancelled", "unconfirmed")]
    doubts = 0
    for n, pc in enumerate(todo):
        if pc.status == "sending":                                    # the bot lost track after the send began: never send it again
            _in_doubt(repo, post, part_no, pc, "the bot lost track of it after the send began")
            continue
        if not repo.claim(pc.id):                                     # another worker holds it: leave it to them
            continue
        try:
            mid, file_id = await _send_piece(repo, gw, post, pc)
        except Exception as exc:  # noqa: BLE001
            how = classify(exc)
            if how != "ambiguous":                                    # certainly not sent: safe to try again later
                repo.mark(pc.id, "pending", error=f"{type(exc).__name__}: {exc}"[:300])
                raise
            _in_doubt(repo, post, part_no, pc, f"{type(exc).__name__} while sending")
            doubts += 1
            if doubts >= 2:                                           # Telegram keeps timing out: stop here, the retry carries on
                raise ChannelBlocked("Telegram keeps timing out") from exc
            continue
        if mid is None:
            repo.mark(pc.id, "skipped", error="audio could not be sent and there was no text to fall back on")
        else:
            repo.mark(pc.id, "sent", message_id=mid, now=now)
        if file_id and pc.payload.get("audio") and pc.payload["audio"] != file_id:
            repo.remember_audio(post.kind, post.content_id, file_id)  # next time Telegram's own ID is used
        if n < len(todo) - 1:
            await sleep(PIECE_PAUSE_SECONDS)


def _in_doubt(repo: Repo, post: PostInfo, part_no: int, pc: PieceInfo, why: str) -> None:
    """Treat the message as delivered and carry on with the continuation. It is NOT sent again."""
    repo.mark(pc.id, "unconfirmed", error=why[:300])
    repo.log(post.chat_id, "post.message_unconfirmed", {"post": post.id, "part": part_no, "piece": pc.piece_no, "why": why})
    repo.alert("warning", f"{post.kind}_message_unconfirmed", post.chat_id,
               f"Part {part_no} of {rules.ACTIVITIES[post.kind].label} may not have reached the channel ({why}). It was not sent "
               "again and the post carried on. Look at the channel; if it is missing, open the post's page and choose Send it again.")


async def _send_piece(repo: Repo, gw: Gateway, post: PostInfo, pc: PieceInfo) -> tuple[int | None, str | None]:
    if pc.kind == "poll":
        q = pc.payload
        return await gw.send_poll(post.chat_id, q["question"], q["options"], q["correct_option_id"], q.get("explanation", "")), None
    if pc.kind == "audio":
        try:
            return await gw.send_audio(post.chat_id, pc.payload["audio"], pc.text or None)
        except Exception as exc:  # noqa: BLE001
            if classify(exc) != "rejected":
                raise
            repo.alert("warning", f"{post.kind}_audio_failed", post.chat_id,
                       f"The audio for {rules.ACTIVITIES[post.kind].label} could not be sent ({type(exc).__name__}); the post went out without it.")
            repo.log(post.chat_id, "post.audio_failed", {"post": post.id, "error": str(exc)[:200]})
            return (await gw.send_text(post.chat_id, pc.text), None) if pc.text else (None, None)
    return await gw.send_text(post.chat_id, pc.text), None


async def _finish_part(repo: Repo, post: PostInfo, part_no: int, now: datetime) -> None:
    """After a part is out: record the publication (part 1), then queue the next part or close the post."""
    if part_no == 1:
        repo.mark_published(post.kind, post.content_id, post.day, now)
    nxt = repo.next_part(post.id)
    act = rules.ACTIVITIES[post.kind]
    if nxt is None:
        repo.complete_post(post.id, now)
        repo.log(post.chat_id, "post.completed", {"kind": post.kind, "item": post.content_id, "post": post.id, "parts": post.parts_total})
        repo.audit("bot", "cm.post.completed", f"{post.kind}:{post.content_id}", None, {"post": post.id, "parts": post.parts_total})
        repo.resolve_alerts([f"{post.kind}_post_failed", f"{post.kind}_content_missing", f"{post.kind}_missed"], post.chat_id,
                            f"Resolved automatically: {act.label} was posted.")
        return
    offsets, t = {}, 0
    for n in sorted(post.delays):
        t += post.delays[n]
        offsets[n] = t
    run_at = max(post.started_at + timedelta(seconds=offsets.get(nxt, 0)), now + timedelta(seconds=post.delays.get(nxt, 0)))
    repo.enqueue(make_key(post.chat_id, post.day, f"{post.kind}.p{nxt}"), KIND_PART,
                 {"post_id": post.id, "part_no": nxt, "kind": post.kind}, post.chat_id, run_at)
    repo.log(post.chat_id, "post.part_sent", {"post": post.id, "part": part_no, "of": post.parts_total})


# ------------------------------------------------------------------ failure of a post (called when the job engine gives up)
def on_job_failed(repo: Repo, job: Job, error: str, now: datetime) -> None:
    """Called by the handler wrapper on the LAST attempt, just before the job becomes dead."""
    if job.kind not in (KIND_START, KIND_PART):
        return                                                        # a dead preflight never closes a post
    kind = job.payload.get("kind")
    post_id = job.payload.get("post_id")
    if post_id is None:
        existing = repo.post_for(job.chat_id, kind, date.fromisoformat(job.payload["date"])) if kind and job.payload.get("date") else None
        post_id = existing.id if existing and existing.status == "running" else None
    if post_id is None or kind is None:
        return
    repo.fail_post(int(post_id), error[:500], now)
    repo.alert("critical", f"{kind}_post_failed", job.chat_id,
               f"{rules.ACTIVITIES[kind].label} stopped part-way: {error[:300]}. Open its history page to retry the unsent parts.")


# ------------------------------------------------------------------ preflight
async def run_preflight(repo: Repo, gw: Gateway, job: Job, now: datetime) -> list[rules.Check]:
    kind, day, chat_id = job.payload["kind"], date.fromisoformat(job.payload["date"]), job.chat_id
    return await preflight(repo, gw, chat_id, kind, day, now)


async def preflight(repo: Repo, gw: Gateway, chat_id: int, kind: str, day: date, now: datetime) -> list[rules.Check]:
    act = rules.ACTIVITIES[kind]
    chat = repo.chat(chat_id)
    if chat is None:
        return []
    tz_ok = valid_timezone(chat.timezone)
    cfg = repo.settings(chat_id, now)
    clock = cfg.get(act.time_key)
    try:
        r = await gw.bot_rights(chat_id)
    except Exception as exc:  # noqa: BLE001  an unreachable Telegram is a warning, not a crash of the check
        r = BotRights("unknown", type(exc).__name__)
    try:
        wh = await gw.webhook_info()
        recent = bool(wh.get("last_error_date")) and (now.timestamp() - float(wh["last_error_date"])) < 3600
        webhook, wh_detail = ("errors", str(wh.get("last_error_message", ""))[:200]) if recent else (("ok", "") if wh.get("url") else ("n/a", ""))
    except Exception:  # noqa: BLE001
        webhook, wh_detail = "unknown", ""
    items, uses = repo.load_items(kind), repo.load_uses(kind)
    repetition_days = int(cfg["repetition_days"])
    ch = choose_item(kind, day, items, uses, repetition_days)
    usable = sum(1 for i in items if not rules.repetition_check(i.key, i.id, day, uses, repetition_days).blocked
                 and not cc.check(kind, i.content, bool(i.audio)).blocking)
    if ch.item is not None:
        item_state, label, detail = "ready", ch.item.label, ""
    elif ch.skipped:
        sid, why = ch.skipped[0]
        item_state = "repeated" if "repetition period" in why else "invalid"
        label, detail = next((i.label for i in items if i.id == sid), "the next item"), why
    elif repo.count_flagged(kind):
        item_state, label, detail = "flagged", f"{repo.count_flagged(kind)} flagged item(s)", "Review the flagged queue and approve one."
    else:
        item_state, label, detail = "none", "", ""
    times = {k: cfg.get(a.time_key) for k, a in rules.ACTIVITIES.items()}
    clash = tuple(rules.clashes(day, chat.timezone, times, int(cfg["post_part_gap_seconds"]))) if tz_ok else ()
    audio = "n/a" if kind not in ("word", "sound") or ch.item is None else ("present" if ch.item.audio else "missing")
    facts = rules.PreflightFacts(kind, bool(clock), tz_ok, _is_paused(cfg, act), r.status, r.detail, webhook, wh_detail, item_state,
                                 label, detail, audio, clash, rules.runway_days(usable), int(cfg["channel.runway_warning_days"]))
    checks = rules.evaluate(facts)
    status = rules.plan_status(checks)
    repo.record_preflight(chat_id, kind, day, status, checks, now)
    healed = []
    for c in checks:
        a = rules.alert_for(kind, c)
        if a:
            repo.alert(a[1], a[0], chat_id, f"{c.label}: {c.detail} ({act.label}, {day:%d %B %Y})")
        elif c.id in rules.ALERTS and c.status in ("pass", "skip"):
            healed.append(f"{kind}_{rules.ALERTS[c.id][0]}")
    if healed:
        repo.resolve_alerts(healed, chat_id, "Resolved automatically: the preflight check passed.")
    repo.log(chat_id, "preflight.done", {"kind": kind, "date": day.isoformat(), "status": status})
    return checks


# ------------------------------------------------------------------ handler wrapper (used by the job runner)
def make_handlers(repo_cm: Callable[[], Any], gw: Gateway, now_fn: Callable[[], datetime],
                  sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> dict[str, Callable[[Job], Awaitable[None]]]:
    """Job kind -> handler. `repo_cm()` returns a context manager yielding a Repo (a SQL session in production)."""

    def guarded(fn):
        async def handler(job: Job) -> None:
            with repo_cm() as repo:
                try:
                    await fn(repo, job)
                except Exception as exc:  # noqa: BLE001
                    if job.attempts > MAX_RETRIES:                    # the engine will bury this job: close the post honestly first
                        on_job_failed(repo, job, f"{type(exc).__name__}: {exc}", now_fn())
                    raise
        return handler

    async def start(repo, job): await run_start(repo, gw, job, now_fn(), sleep)
    async def part(repo, job): await run_part(repo, gw, job, now_fn(), sleep)
    async def pre(repo, job): await run_preflight(repo, gw, job, now_fn())

    return {KIND_START: guarded(start), KIND_PART: guarded(part), KIND_PREFLIGHT: guarded(pre)}
