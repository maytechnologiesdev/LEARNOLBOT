"""Phase 4 flow: the daily class.

    planner (every minute) --queues--> {chat}:{date}:class.pre1      topic time - 60 minutes   preflight
                                       {chat}:{date}:class.review    05:00 (schedule.group.review)   morning review (Phase 5 plugs in here)
                                       {chat}:{date}:class.topic     right after the review          choose the lesson, announce it, queue the class
                                       {chat}:{date}:class.reminder  06:45 (schedule.group.class_reminder)
                                       {chat}:{date}:class.pre2      class start - 60 minutes   preflight
                       class.topic --> s{id}.a0 (session.step)       07:00 (schedule.group.class_start): Phase 3 runs the class
    reconciler (every minute)  closes finished classes (carry-over, plan status) and releases locks that no running class holds

The class itself is ONE Phase 3 session: carried-over sections first, today's lesson, then the final assessment. So the four-hour cap,
the mastery rule, the re-teach loops and the "what is finished is never repeated" rule are the engine's, and carried-over time counts
toward the same cap because it is the same session.

Every step is idempotent: keys make jobs unique, the announcement and the reminder go through the session message outbox (never twice),
and a day's class is one row (cm_class_days) created together with its session. A crash anywhere is repaired by running the step again.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Protocol

from app.cm import class_rules as K
from app.cm import classroom_lock, group_rules, mistakes
from app.cm import session_flow as sflow
from app.cm import session_rules as R
from app.cm.constants import MAX_RETRIES
from app.cm.channel_rules import local_today, plan_days
from app.cm.jobs import Job, make_key
from app.cm.settings_layers import valid_timezone

KIND_REVIEW, KIND_TOPIC, KIND_REMINDER, KIND_PREFLIGHT, KIND_UNLOCK = ("class.review", "class.topic", "class.reminder", "class.preflight", "unlock.session")
MISTAKE_WINDOW_DAYS = 14
UNLOCK_RETRY_BUCKET_MINUTES = 10


# ------------------------------------------------------------------ plug-in points for Phase 5
@dataclass
class Hooks:
    """Phase 5 registers here. The review (05:00) returns the weak concepts that steer today's topic; after_class runs once a class is closed
    (done or unfinished) and is where the take-away button and the assignment are created."""
    review: Callable[..., Awaitable[list[str]]] | None = None
    after_class: Callable[..., Awaitable[None]] | None = None
    review_extras: list = field(default_factory=list)       # Phase 7: more sources of weak concepts (a released mock test or examination)


HOOKS = Hooks()


# ------------------------------------------------------------------ what the flow reads and writes
@dataclass(frozen=True)
class LessonRecord:
    id: int
    chat_id: int
    day: date | None
    topic: str
    intro: str
    objectives: list
    understand: list
    estimated_minutes: int | None
    sections: list
    assessment: list
    carryover: bool
    status: str
    priority: bool
    practice: list = field(default_factory=list)                              # Phase 5: the take-away's question bank

    def as_lesson(self) -> dict:
        return {"topic": self.topic, "intro": self.intro, "objectives": self.objectives, "understand": self.understand,
                "estimated_minutes": self.estimated_minutes, "sections": self.sections, "assessment": self.assessment, "practice": self.practice}


@dataclass(frozen=True)
class ClassDay:
    id: int
    chat_id: int
    day: date
    lesson_plan_id: int | None
    carry_plan_id: int | None
    session_id: int | None
    weak_concepts: tuple[str, ...]
    review_done_at: datetime | None
    topic_announced_at: datetime | None
    reminder_sent_at: datetime | None
    closed_at: datetime | None
    outcome: str
    dropped: tuple
    note: str


class ClassRepo(Protocol):
    """session_flow.SessionRepo (sessions, outbox, jobs, alerts, audit, the lock) plus these."""
    def group(self, chat_id: int): ...
    def connected_groups(self) -> list: ...
    def settings(self, chat_id: int, now: datetime) -> dict: ...
    def reschedule(self, key: str, run_at: datetime) -> bool: ...
    def plan_views(self, chat_id: int) -> list[K.PlanView]: ...
    def lesson(self, plan_id: int) -> LessonRecord | None: ...
    def count_flagged_lessons(self, chat_id: int) -> int: ...
    def revision_concepts(self, chat_id: int) -> dict[str, str]: ...                  # normalised -> label, for concepts flagged for revision
    def class_day(self, chat_id: int, day: date) -> ClassDay | None: ...
    def set_review(self, chat_id: int, day: date, weak: list[str], now: datetime) -> None: ...
    def set_outcome(self, chat_id: int, day: date, outcome: str, note: str, now: datetime) -> None: ...
    def open_class(self, chat_id: int, day: date, lesson_id: int | None, carry_id: int | None, plan: dict, extra_settings: dict,
                   title: str, start_at: datetime, now: datetime) -> int: ...
    def mark_announced(self, chat_id: int, day: date, now: datetime) -> None: ...
    def mark_reminded(self, chat_id: int, day: date, now: datetime) -> None: ...
    def unclosed_classes(self) -> list[tuple[ClassDay, Any]]: ...
    def close_class(self, class_day_id: int, session_id: int, outcome: str, dropped: list, carry: dict | None, now: datetime) -> None: ...
    def open_locks(self) -> list[tuple[int, int | None, str | None, datetime]]: ...
    def unlock_job_active(self, chat_id: int) -> bool: ...
    def mistake_rows(self, chat_id: int, since: date) -> list[tuple[str, str, int]]: ...
    def record_preflight(self, chat_id: int, kind: str, day: date, status: str, checks: list, now: datetime) -> None: ...


class ClassGateway(sflow.Gateway, Protocol):
    async def webhook_info(self) -> dict: ...


def _paused(cfg: dict) -> bool:
    return bool(cfg.get("paused")) or bool(cfg.get("class.paused"))


# ------------------------------------------------------------------ the planner
def plan(repo: ClassRepo, now: datetime) -> dict[str, int]:
    """Queue (or re-time) the day's jobs for today and tomorrow. Safe to run every minute. A job that has not started follows an edited time."""
    queued = retimed = 0
    for g in repo.connected_groups():
        if not valid_timezone(g.timezone):
            continue
        cfg = repo.settings(g.chat_id, now)
        lead = timedelta(minutes=int(cfg["preflight_lead_minutes"]))
        cap = timedelta(minutes=int(cfg["class_cap_minutes"]))
        for day in plan_days(now, g.timezone):
            t = K.class_instants(day, g.timezone, cfg)
            if t["start"] is None:
                continue                                                       # no class time: the daily class is off for this group
            if now > t["start"] + cap + timedelta(hours=1):
                continue
            wanted: list[tuple[str, str, datetime]] = []
            if t["review"]:
                wanted.append((KIND_REVIEW, "class.review", t["review"]))
            wanted.append((KIND_TOPIC, "class.topic", t["topic"] + (timedelta(minutes=2) if t["review"] else timedelta())))   # the review queues it sooner
            if t["reminder"] and now < t["start"]:
                wanted.append((KIND_REMINDER, "class.reminder", t["reminder"]))
            if now < t["topic"]:
                wanted.append((KIND_PREFLIGHT, "class.pre1", t["topic"] - lead))
            if now < t["start"] and t["start"] - lead > t["topic"] - lead + timedelta(minutes=5):
                wanted.append((KIND_PREFLIGHT, "class.pre2", t["start"] - lead))
            for kind, step, run_at in wanted:
                key = make_key(g.chat_id, day, step)
                payload = {"date": day.isoformat()}
                if repo.enqueue(key, kind, payload, g.chat_id, run_at):
                    queued += 1
                    continue
                if kind == KIND_TOPIC:                                              # once the review is done it has brought the topic forward: do not push it back
                    done = repo.class_day(g.chat_id, day)
                    if done is not None and (done.review_done_at is not None or done.session_id is not None):
                        continue
                if repo.reschedule(key, run_at):
                    retimed += 1
    return {"queued": queued, "retimed": retimed}


def start_now_job(repo_enqueue: Callable[..., bool], chat_id: int, day: date, now: datetime, actor: str) -> str:
    """Queue a manual start (used by the dashboard's Start class now). It runs the same topic step with start_now set."""
    key = make_key(chat_id, day, f"class.now.{int(now.timestamp())}")
    repo_enqueue(key, KIND_TOPIC, {"date": day.isoformat(), "start_now": True, "actor": actor}, chat_id, now)
    return key


# ------------------------------------------------------------------ the morning review
async def run_review(repo: ClassRepo, gw: ClassGateway, job: Job, now: datetime) -> None:
    chat_id, day = job.chat_id, date.fromisoformat(job.payload["date"])
    g = repo.group(chat_id)
    if g is None or g.status != "active" or not valid_timezone(g.timezone):
        return
    cfg = repo.settings(chat_id, now)
    if _paused(cfg):
        repo.log(chat_id, "class.skipped_paused", {"step": "review", "date": day.isoformat()})
        return
    weak: list[str] = []
    if HOOKS.review is not None:                                              # Phase 5: yesterday's assignment is reviewed here
        weak = [str(w) for w in (await HOOKS.review(repo, gw, chat_id, day, now) or [])][:20]
    for extra in HOOKS.review_extras:                                         # Phase 7: what a released test found weak
        try:
            weak += [str(w) for w in (await extra(repo, gw, chat_id, day, now) or [])]
        except Exception as exc:  # noqa: BLE001  one source's failure must not stop the morning's topic
            repo.alert("warning", "test_review_hook_failed", chat_id, f"The test results could not steer today's topic: {type(exc).__name__}: {str(exc)[:200]}")
    weak = list(dict.fromkeys(weak))[:20]
    repo.set_review(chat_id, day, weak, now)
    repo.log(chat_id, "class.review_done", {"date": day.isoformat(), "weak": len(weak), "hooked": HOOKS.review is not None})
    key = make_key(chat_id, day, "class.topic")                                # the review is over: announce the topic now, not at the fallback time
    if not repo.enqueue(key, KIND_TOPIC, {"date": day.isoformat()}, chat_id, now):
        repo.reschedule(key, now)


# ------------------------------------------------------------------ the topic announcement (and the class is queued)
def _revision(repo: ClassRepo, chat_id: int, cd: ClassDay | None) -> dict[str, str]:
    out = dict(repo.revision_concepts(chat_id))
    for w in (cd.weak_concepts if cd else ()):
        out.setdefault(R.norm_concept(w), w)
    return out


async def run_topic(repo: ClassRepo, gw: ClassGateway, job: Job, now: datetime) -> None:
    chat_id, day = job.chat_id, date.fromisoformat(job.payload["date"])
    manual, actor = bool(job.payload.get("start_now")), job.payload.get("actor") or "bot"
    g = repo.group(chat_id)
    if g is None or g.status != "active" or not valid_timezone(g.timezone):
        repo.log(chat_id, "class.skipped_chat_not_ready", {"date": day.isoformat()})
        return
    cfg = repo.settings(chat_id, now)
    if not manual and _paused(cfg):
        repo.log(chat_id, "class.skipped_paused", {"step": "topic", "date": day.isoformat()})
        return
    t = K.class_instants(day, g.timezone, cfg)
    start_at = now if manual else t["start"]
    if start_at is None:
        repo.log(chat_id, "class.skipped_off", {"date": day.isoformat()})
        return
    catchup = timedelta(minutes=int(cfg["class.start_catchup_minutes"]))
    cd = repo.class_day(chat_id, day)

    if cd is None or cd.session_id is None:
        if cd is not None and cd.outcome in ("skipped", "missed") and not manual:
            return                                                             # decided earlier; only Start class now overrides
        if not manual and now > start_at + catchup:
            msg = (f"The class for {day:%d %B %Y} did not run: it was due at {cfg['schedule.group.class_start']} and the "
                   f"{cfg['class.start_catchup_minutes']}-minute catch-up window has passed.")
            repo.alert("critical", "class_missed", chat_id, msg)
            repo.set_outcome(chat_id, day, "missed", "the topic step ran after the start window", now)
            repo.audit("bot", "cm.class.missed", f"chat:{chat_id}", None, {"date": day.isoformat()})
            return
        plans = repo.plan_views(chat_id)
        revision = _revision(repo, chat_id, cd)
        carry_v = K.choose_carry(day, plans)
        lesson_v, why = K.choose_lesson(day, plans, set(revision))
        if lesson_v is None and carry_v is None:
            n = repo.count_flagged_lessons(chat_id)
            repo.alert("critical", "class_no_content", chat_id,
                       f"No class can run on {day:%d %B %Y}: no lesson is approved and nothing is carried over."
                       + (f" {n} lesson(s) are flagged and wait for review." if n else " Add and approve a lesson on the Classroom page."))
            repo.set_outcome(chat_id, day, "skipped", "no approved lesson", now)
            repo.log(chat_id, "class.skipped_no_content", {"date": day.isoformat()})
            return
        lesson = repo.lesson(lesson_v.id) if lesson_v else None
        carry = repo.lesson(carry_v.id) if carry_v else None
        plan_dict = K.assemble(lesson.as_lesson() if lesson else None, carry.as_lesson() if carry else None)
        extra = {"lock": bool(g.restriction_enabled), "start_deadline": (start_at + catchup).isoformat(), "daily_class": True}
        sid = repo.open_class(chat_id, day, lesson.id if lesson else None, carry.id if carry else None, plan_dict, extra, plan_dict["title"], start_at, now)
        repo.resolve_alerts(["class_no_content", "class_missed", "class_content_missing"], chat_id, "Resolved automatically: a class was queued.")
        repo.log(chat_id, "class.opened", {"date": day.isoformat(), "session": sid, "lesson": lesson.id if lesson else None,
                                           "carry": carry.id if carry else None, "why": why if lesson else "only the carried-over part"})
        repo.audit(actor, "cm.class.open", f"chat:{chat_id}", None, {"date": day.isoformat(), "session": sid, "lesson": lesson.id if lesson else None,
                                                                    "carry": carry.id if carry else None})
        cd = repo.class_day(chat_id, day)
    elif manual:
        s0 = repo.session(cd.session_id)
        if s0 is not None and s0.status == "scheduled":                       # Start class now on an already queued class: bring its start forward
            repo.reschedule(make_key(chat_id, day, R.step_key_name(s0.id, 0)), now)
            repo.log(chat_id, "class.start_brought_forward", {"session": s0.id, "by": actor})
            repo.audit(actor, "cm.class.start_now", f"session:{s0.id}", None, {"date": day.isoformat()})

    s = repo.session(cd.session_id)
    if s is None or cd.topic_announced_at is not None:
        return
    if s.status != "scheduled" and not (manual and s.status == "running"):
        repo.mark_announced(chat_id, day, now)                                 # the class has already begun: an announcement would be late
        return
    await sflow.say(repo, gw, s, f"topic.p{cd.lesson_plan_id or 0}c{cd.carry_plan_id or 0}", _topic_message(repo, cfg, cd, s, now), lambda: now)
    repo.mark_announced(chat_id, day, now)
    repo.log(chat_id, "class.topic_announced", {"date": day.isoformat(), "session": s.id})


def _topic_message(repo: ClassRepo, cfg: dict, cd: ClassDay, s: Any, now: datetime) -> str:
    lesson = repo.lesson(cd.lesson_plan_id) if cd.lesson_plan_id else None
    carry = repo.lesson(cd.carry_plan_id) if cd.carry_plan_id else None
    base = lesson or carry
    qs = int(s.settings.get("question_seconds", cfg["question_seconds"]))
    if lesson and lesson.estimated_minutes:
        minutes = int(lesson.estimated_minutes) + (K.estimate_minutes(carry.sections, qs) if carry else 0)
    else:
        minutes = K.estimate_minutes(s.plan["sections"], qs)
    mistakes_block = ""
    if cfg.get("class.analysis_enabled") and cfg.get("class.announce_mistakes"):
        rows = repo.mistake_rows(cd.chat_id, cd.day - timedelta(days=MISTAKE_WINDOW_DAYS))
        mistakes_block = mistakes.digest_text(mistakes.digest(rows, int(cfg["class.mistake_min_count"])))
    revision = None
    if cd.weak_concepts and lesson:
        taught = {R.norm_concept(c["name"]) for sec in lesson.sections for c in sec["concepts"]}
        revision = [w for w in cd.weak_concepts if R.norm_concept(w) in taught] or None
    return K.topic_text(
        topic=base.topic if base else s.title,
        intro=(lesson.intro if lesson else "Today we finish what we started last time, from the place where we stopped."),
        objectives=list(base.objectives) if base else [], understand=list(lesson.understand) if lesson else [],
        minutes=minutes, start_clock=cfg.get("schedule.group.class_start"), cap_minutes=int(cfg["class_cap_minutes"]),
        carry_topic=carry.topic if (carry and lesson) else None, changed=(cd.note == "changed"), mistakes_block=mistakes_block, revision=revision)


# ------------------------------------------------------------------ the reminder
async def run_reminder(repo: ClassRepo, gw: ClassGateway, job: Job, now: datetime) -> None:
    chat_id, day = job.chat_id, date.fromisoformat(job.payload["date"])
    cd = repo.class_day(chat_id, day)
    if cd is None or cd.session_id is None or cd.reminder_sent_at is not None:
        return
    cfg = repo.settings(chat_id, now)
    if _paused(cfg):
        return
    s = repo.session(cd.session_id)
    if s is None or s.status != "scheduled":
        return                                                                 # cancelled, or already running: a reminder would be wrong
    lesson = repo.lesson(cd.lesson_plan_id) if cd.lesson_plan_id else None
    qs = int(s.settings.get("question_seconds", cfg["question_seconds"]))
    minutes = int(lesson.estimated_minutes) if lesson and lesson.estimated_minutes else K.estimate_minutes(s.plan["sections"], qs)
    await sflow.say(repo, gw, s, "reminder", K.reminder_text(topic=s.title, start_clock=cfg.get("schedule.group.class_start"), minutes=minutes,
                                                             locked=bool(s.settings.get("lock"))), lambda: now)
    repo.mark_reminded(chat_id, day, now)
    repo.log(chat_id, "class.reminder_sent", {"date": day.isoformat(), "session": s.id})


# ------------------------------------------------------------------ the preflight
async def run_preflight(repo: ClassRepo, gw: ClassGateway, job: Job, now: datetime) -> list:
    return await preflight(repo, gw, job.chat_id, date.fromisoformat(job.payload["date"]), now)


async def preflight(repo: ClassRepo, gw: ClassGateway, chat_id: int, day: date, now: datetime) -> list:
    g = repo.group(chat_id)
    if g is None:
        return []
    cfg = repo.settings(chat_id, now)
    tz_ok = valid_timezone(g.timezone)
    try:
        rights = await gw.group_rights(chat_id)
        verdict = group_rules.evaluate(rights, restriction_enabled=bool(g.restriction_enabled))
        bot, bot_detail = ("ok", "") if verdict.ready else (verdict.state, verdict.detail)
    except Exception as exc:  # noqa: BLE001  an unreachable Telegram is a warning, not a crash of the check
        bot, bot_detail = "unknown", type(exc).__name__
    try:
        wh = await gw.webhook_info()
        allowed = wh.get("allowed_updates")
        recent = bool(wh.get("last_error_date")) and (now.timestamp() - float(wh["last_error_date"])) < 3600
        if allowed and "poll_answer" not in allowed:
            webhook, wh_detail = "missing_updates", "The webhook does not deliver poll answers, so no answer in the class can be counted. Set the webhook again."
        elif recent:
            webhook, wh_detail = "errors", str(wh.get("last_error_message", ""))[:200]
        else:
            webhook, wh_detail = ("ok", "") if wh.get("url") else ("n/a", "")
    except Exception:  # noqa: BLE001
        webhook, wh_detail = "unknown", ""
    backup, backup_detail = "n/a", ""
    if g.restriction_enabled:                                                   # a lock is planned: its backup must be possible BEFORE it is needed
        try:
            perms = await gw.chat_permissions(chat_id)
            backup, backup_detail = ("ok", "") if isinstance(perms, dict) and perms else ("unreadable", "Telegram returned no permissions for the group.")
        except Exception as exc:  # noqa: BLE001
            unreachable = type(exc).__name__ in ("TelegramNetworkError", "TimeoutError", "ClientError", "ConnectionError", "SendDeferred")
            backup, backup_detail = ("unknown" if unreachable else "unreadable"), type(exc).__name__
    plans = repo.plan_views(chat_id)
    revision = _revision(repo, chat_id, repo.class_day(chat_id, day))
    carry_v, (lesson_v, _) = K.choose_carry(day, plans), K.choose_lesson(day, plans, set(revision))
    cd = repo.class_day(chat_id, day)
    lesson_label = repo.lesson(lesson_v.id).topic if lesson_v else ""
    carry_label = repo.lesson(carry_v.id).topic if carry_v else ""
    if cd and cd.session_id:                                                    # the class is already queued: that IS the content
        lesson_label = lesson_label or (repo.lesson(cd.lesson_plan_id).topic if cd.lesson_plan_id else "")
        lesson_v = lesson_v or (K.PlanView(cd.lesson_plan_id or 0, "scheduled", day, False, False, frozenset()) if cd.lesson_plan_id else None)
    flagged = repo.count_flagged_lessons(chat_id)
    state = "ready" if lesson_v else ("flagged" if flagged else "none")
    holding = {c for c, _s, st, _t in repo.open_locks() if st in ("scheduled", "running")}
    stale = any(c == chat_id and c not in holding for c, _s, _st, _t in repo.open_locks())
    facts = K.ClassFacts(tz_ok, tuple(group_rules.schedule_problems(cfg)) if tz_ok else (), _paused(cfg), bot, bot_detail, bool(g.restriction_enabled),
                         webhook, wh_detail, state, lesson_label, carry_label, flagged, K.runway(plans, day), int(cfg["class.runway_warning_days"]),
                         stale, g.state == "no_messages", backup, backup_detail)
    checks = K.evaluate_class(facts)
    status = K.plan_status(checks)
    repo.record_preflight(chat_id, "class", day, status, checks, now)
    healed = []
    for c in checks:
        a = K.alert_for(c)
        if a:
            repo.alert(a[1], a[0], chat_id, f"{c.label}: {c.detail} (class, {day:%d %B %Y})")
        elif c.id in K.ALERTS and c.status in ("pass", "skip"):
            healed.append(K.ALERTS[c.id][0])
    if healed:
        repo.resolve_alerts(healed, chat_id, "Resolved automatically: the preflight check passed.")
    repo.log(chat_id, "class.preflight_done", {"date": day.isoformat(), "status": status})
    return checks


# ------------------------------------------------------------------ unlocking
async def run_unlock(repo: ClassRepo, gw: ClassGateway, job: Job, now: datetime) -> None:
    chat_id, actor = job.chat_id, job.payload.get("actor") or "bot"
    reason = job.payload.get("reason") or "unlocked"
    try:
        result = await classroom_lock.unlock(repo, gw, chat_id, now, f"{reason} ({actor})")
    except Exception as exc:  # noqa: BLE001
        repo.alert("critical", "unlock_failed", chat_id, f"The group could not be unlocked ({type(exc).__name__}: {str(exc)[:160]}). The bot keeps trying. "
                   "If the bot is no longer an admin with the right to restrict members, restore the group's permissions by hand in Telegram.")
        raise
    repo.resolve_alerts(["unlock_failed", "class_lock_stuck"], chat_id, "Resolved automatically: the group was unlocked.")
    repo.log(chat_id, "lock.unlocked", {"result": result, "reason": reason, "actor": actor})
    repo.audit(actor, "cm.lock.unlock", f"chat:{chat_id}", None, {"result": result, "reason": reason})


# ------------------------------------------------------------------ closing a finished class, and the lock reconciler
def _outcome(s: Any) -> str:
    if s.status == "done":
        return "done"
    if s.status == "unfinished":
        return "unfinished"
    return "missed" if (s.pause_reason or "").startswith(K.MISSED_MARK) else "cancelled"


async def close_class(repo: ClassRepo, cd: ClassDay, s: Any, now: datetime) -> str:
    """Decide what the finished class leaves behind, exactly once. done: nothing. unfinished: what is left carries over ONCE (a section
    that was already carried is dropped for the take-away summary instead). cancelled or missed: the lesson goes back to the queue."""
    outcome = _outcome(s)
    carry, dropped = None, []
    if outcome == "unfinished":
        sections, dropped = K.split_unfinished(s.plan, s.cursor)
        lesson = repo.lesson(cd.lesson_plan_id) if cd.lesson_plan_id else None
        if sections and lesson:
            carry = {"topic": lesson.topic, "intro": lesson.intro, "objectives": lesson.objectives, "understand": lesson.understand,
                     "sections": sections, "from_session": s.id, "for_day": cd.day + timedelta(days=1), "practice": lesson.practice}
        elif sections:                                                          # only possible if a carried-over class had no lesson of its own
            dropped += [{"title": x["title"], "concepts": [c["name"] for c in x["concepts"]]} for x in sections]
    repo.close_class(cd.id, s.id, outcome, dropped, carry, now)
    repo.log(cd.chat_id, "class.closed", {"date": cd.day.isoformat(), "outcome": outcome, "carried": len(carry["sections"]) if carry else 0, "dropped": len(dropped)})
    repo.audit("bot", "cm.class.closed", f"session:{s.id}", None, {"outcome": outcome, "carried": len(carry["sections"]) if carry else 0, "dropped": len(dropped)})
    if outcome == "done":
        repo.resolve_alerts(["class_missed", "class_no_content", "session_unfinished"], cd.chat_id, "Closed: the class finished.")
    return outcome


async def reconcile(repo: ClassRepo, gw: ClassGateway | None, now: datetime) -> dict[str, int]:
    """Every minute. (1) Close out classes whose session has ended. (2) Queue an unlock for every lock that no live class holds."""
    out = {"closed": 0, "unlock_queued": 0}
    for cd, s in repo.unclosed_classes():
        outcome = await close_class(repo, cd, s, now)
        out["closed"] += 1
        if outcome in ("done", "unfinished") and HOOKS.after_class is not None and gw is not None:
            try:
                await HOOKS.after_class(repo, gw, cd, s, outcome, now)
            except Exception as exc:  # noqa: BLE001  the class is closed; a failing take-away step must be seen, not repeated blindly
                repo.alert("warning", "class_closing_failed", cd.chat_id, f"The after-class step failed: {type(exc).__name__}: {str(exc)[:200]}")
    if hasattr(repo, "closed_sending_pieces"):                                  # Phase 9: a message the dead process was sending when its session ended is decided here
        for piece_id, sid, chat_id, title, key in repo.closed_sending_pieces():
            repo.mark_piece(piece_id, "unconfirmed", error="the process stopped while this message was being sent")
            repo.log(chat_id, "session.message_unconfirmed", {"session": sid, "key": key, "why": "the process stopped while it was being sent"})
            repo.alert("warning", "session_message_unconfirmed", chat_id,
                       f"A message of the session '{title}' may not have reached the group (the process stopped while it was being sent). It was not sent again. "
                       "Look at the group; if something is missing, say so there.")
            out["pieces_unconfirmed"] = out.get("pieces_unconfirmed", 0) + 1
    for chat_id in classroom_lock.reconcile(repo.open_locks(), now):
        if repo.unlock_job_active(chat_id):
            continue
        key = make_key(chat_id, now.date(), f"unlock.{now:%H}{now.minute // UNLOCK_RETRY_BUCKET_MINUTES}")
        if repo.enqueue(key, KIND_UNLOCK, {"reason": "no running class holds this lock", "actor": "bot"}, chat_id, now):
            out["unlock_queued"] += 1
            repo.log(chat_id, "lock.unlock_queued", {"key": key})
    return out


# ------------------------------------------------------------------ handler wrapper (used by the job runner)
def make_handlers(repo_cm: Callable[[], Any], gw: ClassGateway, now_fn: Callable[[], datetime],
                  sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> dict[str, Callable[[Job], Awaitable[None]]]:
    def guarded(fn, label: str):
        async def handler(job: Job) -> None:
            with repo_cm() as repo:
                try:
                    await fn(repo, gw, job, now_fn())
                except Exception as exc:  # noqa: BLE001
                    if job.attempts > MAX_RETRIES and job.kind != KIND_UNLOCK:     # unlock raises its own, more specific alert
                        repo.alert("critical", f"class_{label}_failed", job.chat_id, f"The class step '{label}' failed {job.attempts} times: {type(exc).__name__}: {str(exc)[:200]}")
                    raise
        return handler

    return {KIND_REVIEW: guarded(run_review, "review"), KIND_TOPIC: guarded(run_topic, "topic"), KIND_REMINDER: guarded(run_reminder, "reminder"),
            KIND_PREFLIGHT: guarded(run_preflight, "preflight"), KIND_UNLOCK: guarded(run_unlock, "unlock")}
