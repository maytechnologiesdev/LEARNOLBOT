"""Phase 6 flow: the interactive half of Sound of the Day, in the group.

    planner (every minute) --queues--> {chat}:{date}:sound.pre    lesson start - 60 minutes   preflight
                                       {chat}:{date}:sound.open   channel post time + sound.lesson_delay_minutes (15)
                           sound.open --> s{id}.a0 (session.step)  Phase 3 teaches the lesson
    reconciler (every minute)  closes finished lessons: records where a cut-off lesson stopped (sound_progress) and what is left

The channel half is Phase 1's staged post with a third kind ("sound"); it needs nothing from this module. The lesson teaches the sound that the
channel posted that day (so the post and the lesson are always the same sound), with these rules from the build document:

  - ONE Phase 3 session of kind "sound": the mastery rule, the re-teach loops and "what is finished is never repeated" are the engine's.
  - Three hours at most (sound_lesson_cap_minutes). It ends early when every idea and the assessment are done.
  - Cut off at three hours: the engine announces that it will continue, the cursor is saved, and `progress_after` records the exact section
    (cm_sound_progress). The next lesson (or an admin's Continue lesson) puts the remainder FIRST, as one session, so completed sections are
    never repeated and carried time counts toward the cap. A lesson is carried automatically at most `sound.max_continuations` times (2); after that
    it waits for an admin.
  - A repeated sound is impossible: the channel's repetition rule (180 days) already chose it.

Every step is idempotent: keys make jobs unique, the announcement goes through the session outbox (never twice), and a day's lesson is one row
(cm_sound_days) created together with its session.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Protocol

from app.cm import class_rules as K
from app.cm import group_rules
from app.cm import session_flow as sflow
from app.cm import session_rules as R
from app.cm import sound_content as sc
from app.cm import sound_rules as SR
from app.cm.channel_rules import plan_days
from app.cm.constants import MAX_RETRIES
from app.cm.jobs import Job, make_key
from app.cm.settings_layers import valid_timezone

KIND_PRE, KIND_OPEN = "sound.preflight", "sound.open"
ACTIVITY = "sound_lesson"


# ------------------------------------------------------------------ what the flow reads and writes
@dataclass(frozen=True)
class SoundRecord:
    id: int
    label: str
    status: str
    content: dict
    audio: str | None


@dataclass(frozen=True)
class SoundDay:
    id: int
    chat_id: int
    day: date
    sound_id: int | None
    carry_progress_id: int | None
    session_id: int | None
    announced_at: datetime | None
    closed_at: datetime | None
    outcome: str
    note: str


@dataclass(frozen=True)
class ProgressRecord:
    id: int
    session_id: int
    chat_id: int
    sound_id: int | None
    topic: str
    completed_sections: int
    stopped_at_section: int | None
    stopped_at_concept: str
    remaining: dict | None
    continuations: int
    status: str
    continued_in_session_id: int | None


class SoundRepo(Protocol):
    """session_flow.SessionRepo (sessions, outbox, jobs, alerts, audit, the lock) plus these."""
    def group(self, chat_id: int): ...
    def connected_groups(self) -> list: ...
    def settings(self, chat_id: int, now: datetime) -> dict: ...
    def sound_clock(self, now: datetime) -> str | None: ...                            # the channel's Sound of the Day time (the lesson follows it)
    def reschedule(self, key: str, run_at: datetime) -> bool: ...
    def live_session(self, chat_id: int) -> Any: ...                                   # a scheduled, running or paused session of the group, or None
    def sound(self, sound_id: int) -> SoundRecord | None: ...
    def post_sound_id(self, day: date) -> int | None: ...                              # the sound the channel posted (or is posting) that local day
    def next_sound_id(self, day: date) -> int | None: ...                              # the sound the channel would post that day
    def sound_day(self, chat_id: int, day: date) -> SoundDay | None: ...
    def set_outcome(self, chat_id: int, day: date, outcome: str, note: str, now: datetime) -> None: ...
    def pending_progress(self, chat_id: int) -> ProgressRecord | None: ...             # the oldest lesson waiting to be continued automatically
    def progress(self, progress_id: int) -> ProgressRecord | None: ...
    def open_lesson(self, chat_id: int, day: date, sound_id: int | None, carry_progress_id: int | None, plan: dict, extra_settings: dict,
                    title: str, start_at: datetime, now: datetime) -> int: ...
    def mark_announced(self, chat_id: int, day: date, now: datetime) -> None: ...
    def unclosed_lessons(self) -> list[tuple[SoundDay, Any]]: ...
    def close_lesson(self, day_id: int, session_id: int, outcome: str, progress: SR.Progress | None, topic: str, sound_id: int | None,
                     carried_progress_id: int | None, now: datetime) -> None: ...
    def record_preflight(self, chat_id: int, kind: str, day: date, status: str, checks: list, now: datetime) -> None: ...


class SoundGateway(sflow.Gateway, Protocol):
    async def webhook_info(self) -> dict: ...


def _paused(cfg: dict) -> bool:
    return bool(cfg.get("paused")) or bool(cfg.get("sound.paused"))


def topic_of(title: str) -> str:
    """'A (carried over) and B' -> 'A and B': what a lesson is called when the rest of it is carried over again."""
    return title.replace(" (carried over) and ", " and ").replace(" (carried over)", "")[:R.TITLE_MAX]


# ------------------------------------------------------------------ the planner
def plan(repo: SoundRepo, now: datetime) -> dict[str, int]:
    """Queue (or re-time) the lesson's jobs for today and tomorrow. Safe to run every minute. A job that has not started follows an edited time."""
    queued = retimed = 0
    for g in repo.connected_groups():
        if not valid_timezone(g.timezone):
            continue
        cfg = repo.settings(g.chat_id, now)
        clock = repo.sound_clock(now)
        cap = timedelta(minutes=int(cfg["sound_lesson_cap_minutes"]))
        for day in plan_days(now, g.timezone):
            t = SR.sound_instants(day, g.timezone, cfg, clock)
            if t["start"] is None:
                continue                                                          # no sound time, or the lesson is off for this group
            if now > t["start"] + cap + timedelta(hours=1):
                continue
            wanted = [(KIND_OPEN, "sound.open", t["start"])]
            if now < t["start"]:
                wanted.insert(0, (KIND_PRE, "sound.pre", t["pre"]))
            for kind, step, run_at in wanted:
                key = make_key(g.chat_id, day, step)
                if repo.enqueue(key, kind, {"date": day.isoformat()}, g.chat_id, run_at):
                    queued += 1
                    continue
                if kind == KIND_OPEN:                                              # once the lesson is queued, a later edit of the time must not pull it back
                    done = repo.sound_day(g.chat_id, day)
                    if done is not None and done.session_id is not None:
                        continue
                if repo.reschedule(key, run_at):
                    retimed += 1
    return {"queued": queued, "retimed": retimed}


def start_now_job(repo_enqueue: Callable[..., bool], chat_id: int, day: date, now: datetime, actor: str, *, sound_id: int | None = None,
                  progress_id: int | None = None, carry_only: bool = False) -> str:
    """Queue a manual lesson (the dashboard's Start lesson now and Continue lesson). It runs the same open step with `manual` set:
    it ignores a pause, the catch-up window and the channel post, and teaches the sound the admin chose."""
    key = make_key(chat_id, day, f"sound.now.{int(now.timestamp())}")
    payload: dict[str, Any] = {"date": day.isoformat(), "manual": True, "actor": actor}
    if sound_id is not None:
        payload["sound_id"] = int(sound_id)
    if progress_id is not None:
        payload["progress_id"] = int(progress_id)
    if carry_only:
        payload["carry_only"] = True
    repo_enqueue(key, KIND_OPEN, payload, chat_id, now)
    return key


# ------------------------------------------------------------------ opening the lesson
async def run_open(repo: SoundRepo, gw: SoundGateway, job: Job, now: datetime) -> None:
    chat_id, day = job.chat_id, date.fromisoformat(job.payload["date"])
    manual, actor = bool(job.payload.get("manual")), job.payload.get("actor") or "bot"
    g = repo.group(chat_id)
    if g is None or g.status != "active" or not valid_timezone(g.timezone):
        repo.log(chat_id, "sound.skipped_chat_not_ready", {"date": day.isoformat()})
        return
    cfg = repo.settings(chat_id, now)
    if not manual and _paused(cfg):
        repo.log(chat_id, "sound.skipped_paused", {"date": day.isoformat()})
        return
    clock = repo.sound_clock(now)
    await reconcile(repo, now)                                                     # a lesson that ended a moment ago is closed (its progress saved) first
    t = SR.sound_instants(day, g.timezone, cfg, clock)
    start_at = now if manual else t["start"]
    if start_at is None:
        repo.log(chat_id, "sound.skipped_off", {"date": day.isoformat()})
        return
    catchup = timedelta(minutes=int(cfg["sound.start_catchup_minutes"]))
    sd = repo.sound_day(chat_id, day)
    if sd is not None and sd.session_id is not None and not manual:
        await _announce_if_needed(repo, gw, sd, cfg, now)                          # a retry after the session was queued: nothing else to do
        return
    if sd is not None and sd.outcome in ("skipped", "missed") and not manual:
        return                                                                     # decided earlier; only an admin's Start lesson now overrides
    if not manual and now > start_at + catchup:
        repo.alert("critical", "sound_lesson_missed", chat_id,
                   f"The Sound of the Day lesson for {day:%d %B %Y} did not run: it was due at {start_at.astimezone(_tz(g.timezone)):%H:%M} and the "
                   f"{cfg['sound.start_catchup_minutes']}-minute catch-up window has passed. Use Start lesson now on the Sounds page if it should still run.")
        repo.set_outcome(chat_id, day, "missed", "the lesson step ran after the start window", now)
        repo.audit("bot", "cm.sound.missed", f"chat:{chat_id}", None, {"date": day.isoformat()})
        return
    prog = None
    if job.payload.get("progress_id") is not None:                                 # an admin's Continue lesson: checked first, so a second press is answered at once
        prog = repo.progress(int(job.payload["progress_id"]))
        if prog is None or not prog.remaining or prog.status not in SR.MANUAL_CONTINUE_STATUSES:
            repo.alert("warning", "sound_lesson_nothing_to_continue", chat_id, "That lesson has nothing left to continue (it was finished or is already being continued).")
            return
    live = repo.live_session(chat_id)
    if live is not None:
        raise sflow.SessionBlocked(f"'{live.title}' is still {live.status} in this group, so the sound lesson cannot start yet")

    # --- which sound, and what is carried
    if prog is not None:
        pass
    elif not manual and cfg.get("sound.auto_continue", True):
        prog = repo.pending_progress(chat_id)
    carry_only = bool(job.payload.get("carry_only"))
    sound_id = None if carry_only else (int(job.payload["sound_id"]) if job.payload.get("sound_id") else repo.post_sound_id(day))
    if sound_id is None and prog is None:
        if not manual and now <= start_at + catchup and repo.next_sound_id(day) is not None:
            raise sflow.SessionBlocked("the channel post for today's sound has not started yet")     # wait for it (the job is retried)
        repo.alert("warning", "sound_lesson_no_sound", chat_id,
                   f"There was no sound to teach on {day:%d %B %Y}: nothing was posted in the channel and nothing was waiting to be continued.")
        repo.set_outcome(chat_id, day, "skipped", "no sound posted", now)
        repo.log(chat_id, "sound.skipped_no_sound", {"date": day.isoformat()})
        return
    rec = repo.sound(sound_id) if sound_id is not None else None
    if sound_id is not None and rec is None:
        repo.set_outcome(chat_id, day, "skipped", "the sound no longer exists", now)
        return
    lesson = None
    if rec is not None:
        try:
            lesson = sc.to_lesson(rec.content)
        except ValueError as exc:
            repo.alert("critical", "sound_lesson_content_invalid", chat_id, f"The lesson for {rec.label} could not be built: {exc}")
            repo.set_outcome(chat_id, day, "skipped", "the sound cannot be taught", now)
            repo.log(chat_id, "sound.skipped_invalid", {"date": day.isoformat(), "sound": sound_id})
            return
    carry = SR.carry_of(prog.topic, prog.remaining) if prog is not None and prog.remaining else None
    plan_dict = K.assemble(lesson, carry)
    want_lock = bool(cfg.get("sound.lock")) and bool(g.restriction_enabled)
    extra = {"lock": want_lock, "start_deadline": (start_at + catchup).isoformat(), "sound_lesson": True, "sound_id": sound_id,
             "carry_progress_id": prog.id if prog is not None else None}
    sid = repo.open_lesson(chat_id, day, sound_id, prog.id if prog is not None else None, plan_dict, extra, plan_dict["title"], start_at, now)
    repo.resolve_alerts(["sound_lesson_missed", "sound_lesson_no_sound", "sound_lesson_content_invalid", "sound_lesson_content_missing"], chat_id,
                        "Resolved automatically: the lesson was queued.")
    repo.log(chat_id, "sound.opened", {"date": day.isoformat(), "session": sid, "sound": sound_id, "carry": prog.id if prog is not None else None, "manual": manual})
    repo.audit(actor, "cm.sound.open", f"chat:{chat_id}", None, {"date": day.isoformat(), "session": sid, "sound": sound_id,
                                                                 "carry": prog.id if prog is not None else None, "manual": manual})
    await _announce_if_needed(repo, gw, repo.sound_day(chat_id, day), cfg, now)


async def _announce_if_needed(repo: SoundRepo, gw: SoundGateway, sd: SoundDay | None, cfg: dict, now: datetime) -> None:
    if sd is None or sd.session_id is None or sd.announced_at is not None:
        return
    s = repo.session(sd.session_id)
    if s is None:
        return
    if s.status != "scheduled":
        repo.mark_announced(sd.chat_id, sd.day, now)                               # the lesson has already begun: an announcement would be late
        return
    rec = repo.sound(sd.sound_id) if sd.sound_id else None
    carry = repo.progress(sd.carry_progress_id) if sd.carry_progress_id else None
    qs = int(s.settings.get("question_seconds", cfg["question_seconds"]))
    text = SR.announce_text(sound_label=rec.label if rec else None, carry_topic=carry.topic if carry else None,
                            minutes=K.estimate_minutes(s.plan["sections"], qs), start_clock=None, cap_minutes=int(s.settings["time_limit_minutes"]),
                            locked=bool(s.settings.get("lock")))
    await sflow.say(repo, gw, s, f"sound.p{sd.sound_id or 0}c{sd.carry_progress_id or 0}", text, lambda: now)
    repo.mark_announced(sd.chat_id, sd.day, now)
    repo.log(sd.chat_id, "sound.announced", {"date": sd.day.isoformat(), "session": s.id})


def _tz(name: str):
    from zoneinfo import ZoneInfo

    return ZoneInfo(name)


# ------------------------------------------------------------------ closing a finished lesson
def _outcome(s: Any) -> str:
    if s.status in ("done", "unfinished"):
        return s.status
    return "missed" if (s.pause_reason or "").startswith(SR.MISSED_MARK) else "cancelled"


async def close_lesson(repo: SoundRepo, sd: SoundDay, s: Any, now: datetime) -> str:
    """Decide what the finished lesson leaves behind, exactly once: where it stopped and what is left (done: nothing)."""
    outcome = _outcome(s)
    cfg = repo.settings(s.chat_id, now)
    carried = repo.progress(sd.carry_progress_id) if sd.carry_progress_id else None
    prog = SR.progress_after("done" if outcome == "done" else "unfinished" if outcome == "unfinished" else "cancelled" if outcome == "cancelled" else "missed",
                             s.plan, s.cursor, carried_continuations=carried.continuations if carried else None,
                             max_continuations=int(cfg["sound.max_continuations"]))
    repo.close_lesson(sd.id, s.id, outcome, prog, topic_of(s.title), sd.sound_id, sd.carry_progress_id, now)
    repo.log(s.chat_id, "sound.closed", {"date": sd.day.isoformat(), "outcome": outcome, "stopped_at": prog.stopped_at_section if prog else None,
                                         "status": prog.status if prog else None})
    repo.audit("bot", "cm.sound.closed", f"session:{s.id}", None, {"outcome": outcome, "stopped_at": prog.stopped_at_section if prog else None})
    if outcome == "done":
        repo.resolve_alerts(["sound_lesson_missed", "sound_lesson_unfinished", "sound_lesson_dropped", "session_unfinished"], s.chat_id, "Closed: the lesson finished.")
    elif prog is not None and outcome == "unfinished":
        if prog.status == "pending":
            repo.alert("info", "sound_lesson_unfinished", s.chat_id,
                       f"'{s.title}' reached its time limit at section {prog.stopped_at_section} ('{prog.stopped_at_concept}'). It will be finished at the start of "
                       "the next Sound of the Day lesson, from that exact place. Nothing completed will be repeated.")
        else:
            repo.alert("warning", "sound_lesson_dropped", s.chat_id,
                       f"'{s.title}' has been carried over {prog.continuations - 1} time(s) and is still not finished, so it will not be carried again by itself. "
                       "Open the Sounds page and press Continue lesson if it should be finished.")
    return outcome


async def reconcile(repo: SoundRepo, now: datetime) -> dict[str, int]:
    out = {"closed": 0}
    for sd, s in repo.unclosed_lessons():
        await close_lesson(repo, sd, s, now)
        out["closed"] += 1
    return out


# ------------------------------------------------------------------ the preflight
async def run_preflight(repo: SoundRepo, gw: SoundGateway, job: Job, now: datetime) -> list:
    return await preflight(repo, gw, job.chat_id, date.fromisoformat(job.payload["date"]), now)


async def preflight(repo: SoundRepo, gw: SoundGateway, chat_id: int, day: date, now: datetime) -> list:
    g = repo.group(chat_id)
    if g is None:
        return []
    cfg = repo.settings(chat_id, now)
    clock = repo.sound_clock(now)
    tz_ok = valid_timezone(g.timezone)
    want_lock = bool(cfg.get("sound.lock")) and bool(g.restriction_enabled)
    try:
        verdict = group_rules.evaluate(await gw.group_rights(chat_id), restriction_enabled=want_lock)
        bot, bot_detail = ("ok", "") if verdict.ready else (verdict.state, verdict.detail)
    except Exception as exc:  # noqa: BLE001  an unreachable Telegram is a warning, not a crash of the check
        bot, bot_detail = "unknown", type(exc).__name__
    try:
        wh = await gw.webhook_info()
        allowed = wh.get("allowed_updates")
        recent = bool(wh.get("last_error_date")) and (now.timestamp() - float(wh["last_error_date"])) < 3600
        if allowed and "poll_answer" not in allowed:
            webhook, wh_detail = "missing_updates", "The webhook does not deliver poll answers, so no answer in the lesson can be counted. Set the webhook again."
        elif recent:
            webhook, wh_detail = "errors", str(wh.get("last_error_message", ""))[:200]
        else:
            webhook, wh_detail = ("ok", "") if wh.get("url") else ("n/a", "")
    except Exception:  # noqa: BLE001
        webhook, wh_detail = "unknown", ""
    sd = repo.sound_day(chat_id, day)
    posted = repo.post_sound_id(day)
    sound_id = sd.sound_id if sd and sd.session_id else (posted or repo.next_sound_id(day))
    state, label, detail, audio = "none", "", "", "n/a"
    rec = repo.sound(sound_id) if sound_id else None
    if rec is not None:
        label, audio = rec.label, ("present" if rec.audio else "missing")
        try:
            sc.to_lesson(rec.content)
            state = "ready" if (posted or (sd and sd.session_id)) else "unposted"
        except ValueError as exc:
            state, detail = "invalid", str(exc)
    live = repo.live_session(chat_id)
    busy = live.title if live is not None and not (sd and sd.session_id == live.id) else ""
    carry = repo.pending_progress(chat_id) if cfg.get("sound.auto_continue", True) else None
    facts = SR.SoundFacts(tz_ok, bool(SR.sound_instants(day, g.timezone, cfg, clock)["start"]) if tz_ok else True, _paused(cfg), bot, bot_detail, webhook, wh_detail,
                          state, label, detail, audio, busy, carry.topic if carry else "")
    checks = SR.evaluate_sound(facts)
    status = SR.plan_status(checks)
    repo.record_preflight(chat_id, ACTIVITY, day, status, checks, now)
    healed = []
    for c in checks:
        a = SR.alert_for(c)
        if a:
            repo.alert(a[1], a[0], chat_id, f"{c.label}: {c.detail} (Sound of the Day lesson, {day:%d %B %Y})")
        elif c.id in SR.ALERTS and c.status in ("pass", "skip"):
            healed.append(SR.ALERTS[c.id][0])
    if healed:
        repo.resolve_alerts(healed, chat_id, "Resolved automatically: the preflight check passed.")
    repo.log(chat_id, "sound.preflight_done", {"date": day.isoformat(), "status": status})
    return checks


# ------------------------------------------------------------------ handler wrapper (used by the job runner)
def make_handlers(repo_cm: Callable[[], Any], gw: SoundGateway, now_fn: Callable[[], datetime],
                  sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> dict[str, Callable[[Job], Awaitable[None]]]:
    def guarded(fn, label: str):
        async def handler(job: Job) -> None:
            with repo_cm() as repo:
                try:
                    await fn(repo, gw, job, now_fn())
                except Exception as exc:  # noqa: BLE001
                    if job.attempts > MAX_RETRIES:
                        repo.alert("critical", f"sound_lesson_{label}_failed", job.chat_id,
                                   f"The Sound of the Day step '{label}' failed {job.attempts} times: {type(exc).__name__}: {str(exc)[:200]}")
                    raise
        return handler

    return {KIND_OPEN: guarded(run_open, "open"), KIND_PRE: guarded(run_preflight, "preflight")}
