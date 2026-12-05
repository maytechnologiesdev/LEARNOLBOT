"""Phase 8 flow: the reports and leaderboards of each group.

    planner (every minute) --creates--> a run for the latest complete week and the latest complete month of each group (once; the settings decide which are on)
                           --queues---> rpt.<kind>.<key>.r{rev}.pre    preflight, 60 minutes before
                                        rpt.<kind>.<key>.r{rev}.build  at the report time of the day after the period ends: the numbers are worked out from the real answers
    build                  --stores---> one report for each learner who answered, the group's leaderboard, the group's analytics (no learner in it)
                           --queues---> rpt.<kind>.<key>.post          the review and leaderboard in the group (through the outbox: never twice)
                                        rpt.<kind>.<key>.send.<id>     one private report for each learner (claimed before it is sent: never twice)
    a learner sends /report   the last 30 days, worked out at that moment from the same data (nothing is stored)

Like the other flows this holds DECISIONS and ORDER only; it talks to a `ReportRepo` (SQL in report_store.py, memory in the tests) and a gateway, and never imports SQLAlchemy
or aiogram. Never twice: one run for a group, a kind and a period (a unique key); every message to the group goes through the outbox (claimed before it is sent, never sent
again; a message in doubt is marked 'unconfirmed' and NOT repeated); a private report is claimed before it is sent; a stored report that was sent is never overwritten by a rebuild.
Every step looks at what already exists first, so a crash anywhere is repaired by running the step again.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from app.cm import group_rules
from app.cm import report_rules as RR
from app.cm import session_rules as R
from app.cm.channel_flow import classify
from app.cm.channel_rules import local_today
from app.cm.constants import MAX_RETRIES
from app.cm.jobs import Job, make_key
from app.cm.session_flow import PieceInfo  # noqa: F401  (the outbox row the repository returns)
from app.cm.settings_layers import valid_timezone

KIND_PRE, KIND_BUILD, KIND_POST, KIND_SEND = "report.pre", "report.build", "report.post", "report.send"
SLACK = timedelta(minutes=30)
SEND_PAUSE_SECONDS = 0.1
LIVE_RUN_STATUSES = ("planned", "built", "late")


class Blocked(Exception):
    """A step that cannot go on yet and must be tried again later (the job engine retries it)."""


# ------------------------------------------------------------------ what the flow reads
@dataclass(frozen=True)
class RunInfo:
    id: int
    chat_id: int
    kind: str
    key: str
    start: date
    end: date
    due_at: datetime
    status: str                      # planned | built | posted | late | failed | cancelled
    revision: int
    origin: str                      # auto | manual
    participants: int = 0
    reports: int = 0
    built_at: datetime | None = None
    posted_at: datetime | None = None
    flag_reason: str = ""

    @property
    def period(self) -> RR.Period:
        return RR.Period(self.kind, self.start, self.end, self.key)

    @property
    def label(self) -> str:
        return f"{RR.PERIOD_LOWER[self.kind]}ly report for {RR.period_label(self.period)}"

    @property
    def local_day(self) -> date:
        return self.end + timedelta(days=1)


@dataclass(frozen=True)
class ReportRow:
    id: int
    run_id: int | None
    chat_id: int
    learner_id: int
    username: str | None
    kind: str
    key: str
    start: date
    end: date
    answered: int
    correct: int
    accuracy: float | None
    strengths: tuple = ()
    weaknesses: tuple = ()
    record: dict = field(default_factory=dict)
    status: str = ""

    def learner_report(self) -> RR.LearnerReport:
        return RR.LearnerReport.from_record(self.learner_id, self.answered, self.correct, self.accuracy, self.strengths, self.weaknesses, self.record)

    @property
    def period(self) -> RR.Period:
        return RR.Period(self.kind, self.start, self.end, self.key)


def _off(cfg: dict) -> bool:
    return bool(cfg.get("paused")) or bool(cfg.get("report.paused"))


# ------------------------------------------------------------------ the planner
def _queue(repo: Any, run: RunInfo, step: str, kind: str, run_at: datetime, payload: dict | None = None) -> bool:
    key = make_key(run.chat_id, run.local_day, RR.job_step(run.kind, run.key, f"r{run.revision}.{step}"))
    return repo.enqueue(key, kind, {"run_id": run.id, "rev": run.revision, "step": step, **(payload or {})}, run.chat_id, run_at)


def plan(repo: Any, now: datetime) -> dict[str, int]:
    """Create the runs the settings call for and queue the jobs of every run still to be built. Safe to run every minute. An automatic run follows an edited report time
    until its preflight is due."""
    created = queued = moved = 0
    for g in repo.connected_groups():
        if not valid_timezone(g.timezone):
            continue
        cfg = repo.settings(g.chat_id, now)
        clock = RR.clock_of(cfg)
        if clock and not _off(cfg):
            today = local_today(now, g.timezone)
            for p in RR.planned_periods(today, cfg):
                due = RR.due_instant(p, g.timezone, clock)
                existing = repo.run_for(g.chat_id, p.kind, p.key)
                if existing is None:
                    if not RR.catchup_ok(now, due, int(cfg["report.catchup_hours"])):
                        continue                                                    # a period whose time passed long ago is not reported by itself (an admin can build it)
                    _id, new = repo.create_run(g.chat_id, p, due, "auto", "system", now)
                    created += 1 if new else 0
                elif existing.status == "planned" and existing.origin == "auto" and existing.due_at != due and now < min(existing.due_at, due) - SLACK:
                    repo.move_run(existing.id, due, now)
                    moved += 1
        for run in repo.live_runs(g.chat_id):
            queued += _queue_jobs(repo, run, cfg, now)
    return {"created": created, "queued": queued, "moved": moved}


def _queue_jobs(repo: Any, run: RunInfo, cfg: dict, now: datetime) -> int:
    if run.status != "planned":
        return 0
    n = 0
    lead = timedelta(minutes=int(cfg.get("preflight_lead_minutes", 60)))
    if run.due_at - lead >= now - SLACK:
        n += _queue(repo, run, "pre", KIND_PRE, run.due_at - lead)
    n += _queue(repo, run, "build", KIND_BUILD, run.due_at)                             # late is fine: it builds, then decides by the catch-up rule whether to post
    return n


def build_now_job(repo: Any, run: RunInfo, now: datetime, actor: str) -> str:
    """The dashboard's Build now: the same build step with `manual` set, under a new key (it also posts and sends, whatever the lateness)."""
    key = make_key(run.chat_id, run.local_day, RR.job_step(run.kind, run.key, f"r{run.revision}.build.m{int(now.timestamp())}"))
    repo.enqueue(key, KIND_BUILD, {"run_id": run.id, "rev": run.revision, "step": "build", "manual": True, "actor": actor}, run.chat_id, now)
    return key


def queue_delivery(repo: Any, run: RunInfo, cfg: dict, now: datetime, actor: str = "bot", manual: bool = False, post: bool | None = None, send: bool | None = None) -> dict[str, int]:
    """Queue the group post and the private reports. Automatic: each once (the keys are fixed). Manual (Send now, Post again): new keys, and only reports not yet sent."""
    out = {"post": 0, "send": 0}
    suffix = f".m{int(now.timestamp())}" if manual else ""
    if post if post is not None else cfg.get("report.post_group", True):
        key = make_key(run.chat_id, run.local_day, RR.job_step(run.kind, run.key, "post" + suffix))
        if repo.enqueue(key, KIND_POST, {"run_id": run.id, "name": "post" + suffix, "manual": manual, "actor": actor}, run.chat_id, now):
            out["post"] += 1
    if send if send is not None else cfg.get("report.private", True):
        for rid in repo.report_ids(run.id, ("", "skipped") if manual else ("",)):
            key = make_key(run.chat_id, run.local_day, RR.job_step(run.kind, run.key, f"send.{rid}" + suffix))
            if repo.enqueue(key, KIND_SEND, {"report_id": rid, "manual": manual}, run.chat_id, now):
                out["send"] += 1
    return out


# ------------------------------------------------------------------ one tracked message to the group
async def say(repo: Any, gw: Any, run: RunInfo, name: str, text: str) -> None:
    """The outbox: a message is claimed before it is sent, so a retry or a second run never sends it again. A message the bot cannot be sure about
    (a timeout after the request left) is marked 'unconfirmed' and not sent again; the dashboard says so."""
    parts = R.split_message(text)
    for n, part in enumerate(parts, 1):
        pc = repo.report_piece(run.id, f"{name}.{n}", part, {})
        if pc.status in ("sent", "unconfirmed"):
            continue
        if pc.status == "sending":
            _doubt(repo, run, pc, "the bot lost track of it after the send began")
            continue
        if not repo.claim_report_piece(pc.id):
            continue
        try:
            mid = await gw.send_text(run.chat_id, pc.text)
        except Exception as exc:  # noqa: BLE001
            if classify(exc) != "ambiguous":
                repo.mark_report_piece(pc.id, "pending", error=f"{type(exc).__name__}: {exc}"[:300])
                raise
            _doubt(repo, run, pc, f"{type(exc).__name__} while sending")
            continue
        repo.mark_report_piece(pc.id, "sent", message_id=mid)
        await asyncio.sleep(0)


def _doubt(repo: Any, run: RunInfo, pc: Any, why: str) -> None:
    repo.mark_report_piece(pc.id, "unconfirmed", error=why[:300])
    repo.log(run.chat_id, "report.message_unconfirmed", {"run": run.id, "key": pc.key, "why": why})
    repo.alert("warning", "report_message_unconfirmed", run.chat_id,
               f"A message about the {run.label} may not have reached the group ({why}). It was not sent again. Look at the group; if something is missing, post it again from the Reports page.")


def _stale(run: RunInfo | None, job: Job, manual: bool = False) -> bool:
    return run is None or run.status == "cancelled" or (not manual and "rev" in job.payload and int(job.payload["rev"]) != run.revision)


# ------------------------------------------------------------------ the preflight
async def run_preflight(repo: Any, gw: Any, job: Job, now: datetime) -> list:
    run = repo.run(int(job.payload["run_id"]))
    if _stale(run, job):
        return []
    return await preflight(repo, gw, run, now)


async def preflight(repo: Any, gw: Any, run: RunInfo, now: datetime) -> list:
    g = repo.group(run.chat_id)
    if g is None:
        return []
    cfg = repo.settings(run.chat_id, now)
    tz_ok = valid_timezone(g.timezone)
    try:
        verdict = group_rules.evaluate(await gw.group_rights(run.chat_id), restriction_enabled=False)
        bot, bot_detail = ("ok", "") if verdict.ready else (verdict.state, verdict.detail)
    except Exception as exc:  # noqa: BLE001  an unreachable Telegram is a warning, not a crash of the check
        bot, bot_detail = "unknown", type(exc).__name__
    facts = RR.ReportFacts(run.kind, tz_ok, RR.enabled(run.kind, cfg) or run.origin == "manual", _off(cfg), bot, bot_detail, repo.answers_count(run.chat_id, run.start, run.end),
                           RR.time_clash(RR.clock_of(cfg), cfg), bool(cfg.get("report.private", True)))
    checks = RR.evaluate_report(facts)
    status = RR.plan_status(checks)
    repo.record_preflight(run.chat_id, "report", run.local_day, status, checks, now)
    healed = []
    for c in checks:
        a = RR.alert_for(c)
        if a:
            repo.alert(a[1], a[0], run.chat_id, f"{c.label}: {c.detail} ({run.label})")
        elif c.id in RR.ALERTS and c.status in ("pass", "skip"):
            healed.append(RR.ALERTS[c.id][0])
    if healed:
        repo.resolve_alerts(healed, run.chat_id, "Resolved automatically: the preflight check passed.")
    repo.log(run.chat_id, "report.preflight_done", {"run": run.id, "status": status})
    return checks


# ------------------------------------------------------------------ building: the numbers, from the real answers
def compute(repo: Any, chat_id: int, p: RR.Period, tz: str, cfg: dict) -> tuple[list[RR.LearnerReport], list[RR.Entry], dict]:
    """The reports, the leaderboard and the analytics of one period. Pure reads: nothing is stored here (so retention can use it to summarise a period before its rows go)."""
    threshold, minimum = int(cfg["mastery_threshold"]), int(cfg["min_responders"])
    tallies = repo.tallies(chat_id, p.start, p.end, tz)
    qrows = repo.question_rows(chat_id, p.start, p.end, tz)
    prev_key = RR.previous_period(p).key
    past = repo.past_points(chat_id, p.kind, p.start, int(cfg.get("report.history_periods", 6)))
    reports = RR.build_reports(tallies, threshold=threshold, past=past, history_periods=int(cfg.get("report.history_periods", 6)), previous_key=prev_key)
    analytics = RR.analyse_group(tallies, qrows, p, threshold=threshold, min_responders=minimum, previous=repo.analytics(chat_id, p.kind, prev_key), shown=int(cfg.get("report.concepts_shown", 3)) + 2)
    entries = RR.rank_learners(reports, str(cfg.get("leaderboard.basis", "correct")), int(cfg.get("leaderboard.min_answers", 10)))
    return reports, entries, analytics


async def run_build(repo: Any, gw: Any, job: Job, now: datetime) -> None:
    run = repo.run(int(job.payload["run_id"]))
    manual, actor = bool(job.payload.get("manual")), job.payload.get("actor") or "bot"
    if _stale(run, job, manual):
        return
    g = repo.group(run.chat_id)
    if g is None or g.status != "active" or not valid_timezone(g.timezone):
        repo.log(run.chat_id, "report.skipped_chat_not_ready", {"run": run.id})
        return
    cfg = repo.settings(run.chat_id, now)
    if not manual and _off(cfg):
        repo.log(run.chat_id, "report.skipped_paused", {"step": "build", "run": run.id})
        return
    reports, entries, analytics = compute(repo, run.chat_id, run.period, g.timezone, cfg)
    names = repo.names(run.chat_id, [r.learner for r in reports])
    late = not manual and not RR.catchup_ok(now, run.due_at, int(cfg["report.catchup_hours"]))
    repo.store_build(run.id, reports, names, entries, analytics, "late" if late else "built", now)
    repo.log(run.chat_id, "report.built", {"run": run.id, "kind": run.kind, "key": run.key, "learners": len(reports), "late": late, "manual": manual})
    repo.audit(actor, "cm.report.build", f"run:{run.id}", {"status": run.status}, {"status": "late" if late else "built", "learners": len(reports), "answers": analytics["answers"]})
    if late:
        repo.alert("info", "report_late", run.chat_id, f"The {run.label} was built late ({now:%d %b %H:%M} UTC), so it was not posted or sent by itself. "
                   "Open the Reports page and press Post now or Send now if you still want it to go out.")
        return
    repo.resolve_alerts(["report_late", "report_failed"], run.chat_id, "Resolved automatically: the report was built.")
    queue_delivery(repo, run, cfg, now, actor, manual=manual)


# ------------------------------------------------------------------ the group's post
async def run_post(repo: Any, gw: Any, job: Job, now: datetime) -> None:
    run = repo.run(int(job.payload["run_id"]))
    manual = bool(job.payload.get("manual"))
    if _stale(run, job, True) or run.status not in ("built", "posted", "late"):
        return
    g = repo.group(run.chat_id)
    if g is None or g.status != "active" or not valid_timezone(g.timezone):
        return
    cfg = repo.settings(run.chat_id, now)
    if not manual and _off(cfg):
        repo.log(run.chat_id, "report.skipped_paused", {"step": "post", "run": run.id})
        return
    a = repo.analytics(run.chat_id, run.kind, run.key)
    if a is None:
        raise Blocked("the analytics of this run are not stored yet")
    entries, names = repo.leaderboard(run.chat_id, run.kind, run.key)
    text = RR.group_post_text(run.period, a, entries, names, mode=str(cfg.get("leaderboard.display", "names")), basis=str(cfg.get("leaderboard.basis", "correct")),
                              size=int(cfg.get("leaderboard.size", 10)), shown=int(cfg.get("report.concepts_shown", 3)), private_sent=bool(cfg.get("report.private", True)) and run.reports > 0)
    await say(repo, gw, run, str(job.payload.get("name") or "post"), text)
    repo.set_run_posted(run.id, now)
    repo.log(run.chat_id, "report.posted", {"run": run.id, "manual": manual})
    repo.audit(job.payload.get("actor") or "bot", "cm.report.post", f"run:{run.id}", None, {"manual": manual})


# ------------------------------------------------------------------ one learner's private report
async def run_send(repo: Any, gw: Any, job: Job, now: datetime, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
    """Claimed before it is sent; a learner who never started the bot is 'unreachable' (normal); a timeout is 'unconfirmed' and NOT sent again."""
    row = repo.claim_report(int(job.payload["report_id"]))
    if row is None:
        return
    cfg = repo.settings(row.chat_id, now)
    manual = bool(job.payload.get("manual"))
    if not manual and not cfg.get("report.private", True):
        repo.mark_report(row.id, "skipped", now)
        return
    entries, _names = repo.leaderboard(row.chat_id, row.kind, row.key)
    text = RR.private_report_text(row.period, row.learner_report(), threshold=int(cfg["mastery_threshold"]), place=RR.place_of(entries, row.learner_id),
                                  show_place=str(cfg.get("leaderboard.display", "names")) != "off")
    try:
        parts = R.split_message(text)
        for n, part in enumerate(parts):
            await gw.send_text(row.learner_id, part)
            if n < len(parts) - 1:
                await sleep(SEND_PAUSE_SECONDS)
    except Exception as exc:  # noqa: BLE001
        how = classify(exc)
        if how == "rejected":
            repo.mark_report(row.id, "unreachable", now)
            repo.log(row.chat_id, "report.unreachable", {"report": row.id})
            return
        if how == "ambiguous":
            repo.mark_report(row.id, "unconfirmed", now)
            repo.alert("warning", "report_unconfirmed", row.chat_id, "A private report may not have reached a learner (a timeout while sending). It was not sent again.")
            return
        repo.mark_report(row.id, "", now)                                              # rate limited: certainly not sent, so it can be tried again
        raise
    repo.mark_report(row.id, "sent", now)


# ------------------------------------------------------------------ what a learner asks for: the last 30 days, now
def ondemand(repo: Any, learner_id: int, now: datetime) -> str:
    """/report. Worked out at the moment from the same data, for each group the learner has answered in. Nothing is stored, so it never outlives the retention period."""
    sections, thresholds = [], []
    for chat_id, title, tz in repo.learner_groups(learner_id):
        tz = tz if valid_timezone(tz) else "UTC"
        today = local_today(now, tz)
        p = RR.Period("custom", today - timedelta(days=RR.ONDEMAND_DAYS - 1), today, "last30")
        cfg = repo.settings(chat_id, now)
        thresholds.append(int(cfg["mastery_threshold"]))
        reports = RR.build_reports(repo.learner_tallies(chat_id, learner_id, p.start, p.end, tz), threshold=thresholds[-1], past={}, history_periods=0)
        if reports:
            sections.append((title or "your group", p, reports[0]))
    return RR.ondemand_text(sections, min(thresholds) if thresholds else 60)


# ------------------------------------------------------------------ handlers for the job runner
def make_handlers(repo_cm: Callable[[], Any], gw: Any, now_fn: Callable[[], datetime],
                  sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> dict[str, Callable[[Job], Awaitable[None]]]:
    def guarded(fn, label: str):
        async def handler(job: Job) -> None:
            with repo_cm() as repo:
                try:
                    if fn is run_send:
                        await fn(repo, gw, job, now_fn(), sleep)
                    else:
                        await fn(repo, gw, job, now_fn())
                except Exception as exc:  # noqa: BLE001
                    if job.attempts > MAX_RETRIES:
                        repo.alert("warning", f"report_{label}_failed", job.chat_id, f"The report step '{label}' failed {job.attempts} times: {type(exc).__name__}: {str(exc)[:200]}")
                    raise
        return handler

    return {KIND_PRE: guarded(run_preflight, "pre"), KIND_BUILD: guarded(run_build, "build"), KIND_POST: guarded(run_post, "post"), KIND_SEND: guarded(run_send, "send")}


def job_kinds() -> list[str]:
    return [KIND_PRE, KIND_BUILD, KIND_POST, KIND_SEND]
