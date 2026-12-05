"""Phase 7 flow: the Saturday mock test and the three-weekly examination.

    planner (every minute) --creates--> a test row for each day the settings call for (a mock test on the Saturday, an examination every three weeks)
                           --queues---> t{id}r{rev}.prepare   build the questions from the lessons taught in the cycle   (the preflight lead + 60 minutes before)
                                        t{id}r{rev}.pre       preflight, 24 hours before (the document's lead for tests)
                                        t{id}r{rev}.ann24     "tomorrow" announcement in the group, 24 hours before
                                        t{id}r{rev}.ann1      "in an hour" announcement, 1 hour before
                                        t{id}r{rev}.open      the button is posted; learners can start
    a learner taps the button  --/start tst_N--> tap()        the attempt starts, the learner's own timer runs, the first question is sent privately
    a learner answers                            answer()     marked at once by its marking rule, stored; the last answer hands the attempt in
    sweep (every minute)       expires attempts whose timer ran out, closes a test when its window ends, queues the release
    release                    marks again, analyses, posts the group summary and leaderboard, queues one private report per attempt, steers the next topics

Like the other flows this holds DECISIONS and ORDER only; it talks to a `TestRepo` (SQL in test_store.py, memory in the tests) and a gateway, and never imports
SQLAlchemy or aiogram. A test is not a Phase 3 session: it is taken privately, so the group is never locked and the session engine is not involved.

Never twice: one test of a kind for a group and a day (a unique key); every message to the group goes through the test outbox (claimed before it is sent, never sent again,
a message in doubt is marked 'unconfirmed' and NOT repeated); a private report is claimed before it is sent; the learner's statistics are added once (a stamp on the attempt);
a question is answered once. Every step looks at what already exists first, so a crash anywhere is repaired by running the step again.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from app.cm import assign_rules as AR
from app.cm import class_flow
from app.cm import constants as C
from app.cm import group_rules
from app.cm import session_rules as R
from app.cm import test_rules as T
from app.cm import outage
from app.cm.channel_flow import classify
from app.cm.channel_rules import local_today
from app.cm.constants import MAX_RETRIES
from app.cm.jobs import Job, make_key
from app.cm.session_flow import PieceInfo  # noqa: F401  (the outbox row the repository returns)
from app.cm.settings_layers import valid_timezone

RESULT_PAUSE_SECONDS = 0.1


class Blocked(Exception):
    """A step that cannot go on yet and must be tried again later (the job engine retries it)."""


# ------------------------------------------------------------------ what the flow reads
@dataclass(frozen=True)
class TestInfo:
    __test__ = False                                   # not a pytest class
    id: int
    kind: str
    chat_id: int
    scheduled_for: datetime
    duration_minutes: int
    pass_mark: int
    status: str
    window_closes_at: datetime
    local_date: date
    revision: int
    question_count: int
    origin: str
    allow_retake: bool = False
    retake_learners: tuple = ()
    plan: dict = field(default_factory=dict)
    results: dict = field(default_factory=dict)
    weak_concepts: tuple = ()
    flag_reason: str = ""
    opened_at: datetime | None = None
    closed_at: datetime | None = None
    released_at: datetime | None = None

    @property
    def label(self) -> str:
        return f"{T.LABELS[self.kind]} of {self.local_date:%d %B %Y}"


@dataclass(frozen=True)
class AttemptInfo:
    id: int
    test_id: int
    learner_id: int
    attempt_no: int
    username: str | None
    started_at: datetime
    deadline_at: datetime
    status: str
    cursor: int
    answered: int
    correct: int
    skipped: int
    score: float | None = None
    passed: bool | None = None
    seconds_taken: int | None = None
    submitted_at: datetime | None = None
    notice_status: str = ""
    result_status: str = ""
    stats_recorded: bool = False


def supported(repo: Any) -> bool:
    return bool(getattr(repo, "tests_supported", False))


def _off(cfg: dict) -> bool:
    return bool(cfg.get("paused")) or bool(cfg.get("test.paused"))


def _tz(g) -> str:
    return g.timezone


# ------------------------------------------------------------------ the planner
def _queue(repo: Any, t: TestInfo, step: str, kind_suffix: str, run_at: datetime, payload: dict | None = None) -> bool:
    key = make_key(t.chat_id, t.local_date, f"t{t.id}r{t.revision}.{step}")
    return repo.enqueue(key, f"{t.kind}.{kind_suffix}", {"test_id": t.id, "rev": t.revision, "step": step, **(payload or {})}, t.chat_id, run_at)


def plan(repo: Any, now: datetime) -> dict[str, int]:
    """Create the tests the settings call for and queue the jobs of every live test. Safe to run every minute. An automatic test follows an edited setting until its
    24-hour announcement is due; after that only Reschedule changes it."""
    queued = created = changed = cancelled = 0
    for g in repo.connected_groups():
        if not valid_timezone(g.timezone):
            continue
        cfg = repo.settings(g.chat_id, now)
        want = T.planned_days(local_today(now, g.timezone), cfg)
        wanted = set(want)
        for kind, day in want:
            p = T.params(kind, day, g.timezone, cfg)
            existing = repo.test_on(g.chat_id, kind, day, any_status=True)      # a cancelled or missed test is not made again by itself
            if p is None:
                continue
            if existing is None:
                if now > p["scheduled_for"]:
                    continue                                                   # a time that has already passed is never made into a test by itself
                _id, new = repo.create_test(g.chat_id, kind, day, p, "auto", "system", now)
                created += 1 if new else 0
            elif T.follows_settings(existing.origin, existing.status, existing.scheduled_for, now) and _differs(existing, p):
                repo.update_schedule(existing.id, p, now, bump=existing.scheduled_for != p["scheduled_for"])
                changed += 1
        for t in repo.live_tests(g.chat_id):
            if t.origin == "auto" and t.status in T.EDITABLE_STATUSES and (t.kind, t.local_date) not in wanted and now < t.scheduled_for - timedelta(hours=T.ANNOUNCE_FAR_HOURS):
                repo.transition(t.id, T.EDITABLE_STATUSES, "cancelled", now, flag_reason="No longer scheduled by the settings.")
                repo.log(t.chat_id, "test.auto_cancelled", {"test": t.id, "kind": t.kind})
                cancelled += 1
        for t in repo.live_tests(g.chat_id):
            queued += _queue_jobs(repo, t, cfg, now)
    return {"created": created, "queued": queued, "changed": changed, "cancelled": cancelled}


def _differs(t: TestInfo, p: dict) -> bool:
    return (t.scheduled_for, t.duration_minutes, t.pass_mark, t.window_closes_at, t.question_count) != (
        p["scheduled_for"], p["duration_minutes"], p["pass_mark"], p["window_closes_at"], p["question_count"])


def _queue_jobs(repo: Any, t: TestInfo, cfg: dict, now: datetime) -> int:
    n = 0
    if t.status in ("open", "closed"):
        return 0
    times = T.job_times(t.scheduled_for, cfg)
    slack = timedelta(minutes=30)
    if t.status in T.EDITABLE_STATUSES:
        n += _queue(repo, t, "prepare", "prepare", times["prepare"])               # late is fine: it builds the set
        if times["pre"] >= now - slack:
            n += _queue(repo, t, "pre", "pre", times["pre"])
        if times["ann24"] >= now - slack:
            n += _queue(repo, t, "ann24", "announce", times["ann24"], {"which": "ann24"})
        if times["ann1"] >= now - slack:
            n += _queue(repo, t, "ann1", "announce", times["ann1"], {"which": "ann1"})
        n += _queue(repo, t, "open", "open", times["open"])
    return n


def start_now_jobs(repo: Any, t: TestInfo, now: datetime, actor: str) -> str:
    """The dashboard's Start now: the same open step with `manual` set, under a new key."""
    key = make_key(t.chat_id, t.local_date, f"t{t.id}r{t.revision}.open.m{int(now.timestamp())}")
    repo.enqueue(key, f"{t.kind}.open", {"test_id": t.id, "rev": t.revision, "step": "open", "manual": True, "actor": actor}, t.chat_id, now)
    return key


def notify_job(repo: Any, t: TestInfo, what: str, now: datetime, extra: dict | None = None) -> str:
    """A notice to the group about a change an admin made (moved, cancelled, extended)."""
    key = make_key(t.chat_id, t.local_date, f"t{t.id}r{t.revision}.notify.{what}{int(now.timestamp())}")
    repo.enqueue(key, f"{t.kind}.notify", {"test_id": t.id, "rev": t.revision, "what": what, **(extra or {})}, t.chat_id, now)
    return key


# ------------------------------------------------------------------ one tracked message to the group
async def say(repo: Any, gw: Any, t: TestInfo, name: str, text: str, button: dict | None = None) -> None:
    """The outbox: a message is claimed before it is sent, so a retry or a second run never sends it again. A message the bot cannot be sure about
    (a timeout after the request left) is marked 'unconfirmed' and not sent again; the dashboard says so."""
    parts = R.split_message(text)
    for n, part in enumerate(parts, 1):
        with_button = button if (button and n == len(parts)) else None
        pc = repo.test_piece(t.id, f"{name}.{n}", part, {"button": with_button} if with_button else {})
        if pc.status in ("sent", "unconfirmed"):
            continue
        if pc.status == "sending":
            _doubt(repo, t, pc, "the bot lost track of it after the send began")
            continue
        if not repo.claim_test_piece(pc.id):
            continue
        try:
            btn = (pc.payload or {}).get("button")
            mid = await (gw.send_button_message(t.chat_id, pc.text, btn["text"], btn["url"]) if btn else gw.send_text(t.chat_id, pc.text))
        except Exception as exc:  # noqa: BLE001
            if classify(exc) != "ambiguous":
                repo.mark_test_piece(pc.id, "pending", error=f"{type(exc).__name__}: {exc}"[:300])
                raise
            _doubt(repo, t, pc, f"{type(exc).__name__} while sending")
            continue
        repo.mark_test_piece(pc.id, "sent", message_id=mid)
        await asyncio.sleep(0)


def _doubt(repo: Any, t: TestInfo, pc: Any, why: str) -> None:
    repo.mark_test_piece(pc.id, "unconfirmed", error=why[:300])
    repo.log(t.chat_id, "test.message_unconfirmed", {"test": t.id, "key": pc.key, "why": why})
    repo.alert("warning", "test_message_unconfirmed", t.chat_id,
               f"A message about the {t.label} may not have reached the group ({why}). It was not sent again. Look at the group; if something is missing, say so there.")


def _stale(t: TestInfo | None, job: Job) -> bool:
    return t is None or t.revision != int(job.payload.get("rev", t.revision)) or t.status in ("cancelled", "missed", "released")


# ------------------------------------------------------------------ preparing the questions
async def build_for(repo: Any, t: TestInfo, cfg: dict, now: datetime, actor: str = "bot") -> tuple[int, str]:
    """Build (or rebuild) the questions of a test from what was taught in its cycle. Returns (how many, the status the test ends in)."""
    start, end = T.cycle_of(t.kind, t.local_date, cfg)
    sources = repo.sources(t.chat_id, start, end)
    stats = repo.class_stats(t.chat_id)
    flagged = set(repo.revision_concepts(t.chat_id))
    mocks = repo.mock_rates(t.chat_id, start, end) if t.kind == "exam" else {}
    cfg2 = {**cfg, f"{t.kind}.question_count": t.question_count or cfg[f"{t.kind}.question_count"]}
    chosen, record = T.build_test(t.kind, cfg2, t.local_date, sources, stats, flagged, mocks, f"{t.chat_id}:{t.local_date}:{t.kind}:{t.id}:{t.plan.get('rebuilt', 0) + 1}")
    blocking, warnings = T.set_problems(t.kind, chosen, t.question_count)
    status = "draft" if blocking else "ready"
    reason = " ".join(blocking)
    record.update({"built_by": actor, "built_at": now.isoformat(), "rebuilt": t.plan.get("rebuilt", 0) + 1, "warnings": warnings})
    repo.replace_questions(t.id, chosen, record, status, reason, now)
    if blocking:
        repo.alert("warning", "test_set_short", t.chat_id,
                   f"The {t.label} has too few questions: {reason} Add practice questions to the lessons taught in the cycle, or write the questions by hand on the Tests page.")
    else:
        repo.resolve_alerts(["test_set_short", "test_content_missing"], t.chat_id, "Resolved automatically: the test has its questions.")
        if warnings:
            repo.alert("info", "test_set_short", t.chat_id, f"{t.label}: {' '.join(warnings)}")
    repo.log(t.chat_id, "test.built", {"test": t.id, "questions": len(chosen), "status": status, "by": actor})
    return len(chosen), status


async def run_prepare(repo: Any, gw: Any, job: Job, now: datetime) -> None:
    t = repo.test(int(job.payload["test_id"]))
    if _stale(t, job) or t.status not in ("planned", "draft"):
        return                                                                       # ready already (built or written by an admin): never rebuilt behind their back
    if t.plan.get("edited_by"):
        return
    g = repo.group(t.chat_id)
    if g is None or g.status != "active" or not valid_timezone(g.timezone):
        return
    cfg = repo.settings(t.chat_id, now)
    if _off(cfg):
        repo.log(t.chat_id, "test.skipped_paused", {"step": "prepare", "test": t.id})
        return
    await build_for(repo, t, cfg, now)


# ------------------------------------------------------------------ the preflight
async def run_preflight(repo: Any, gw: Any, job: Job, now: datetime) -> list:
    t = repo.test(int(job.payload["test_id"]))
    if _stale(t, job):
        return []
    return await preflight(repo, gw, t, now)


async def preflight(repo: Any, gw: Any, t: TestInfo, now: datetime) -> list:
    g = repo.group(t.chat_id)
    if g is None:
        return []
    cfg = repo.settings(t.chat_id, now)
    tz_ok = valid_timezone(g.timezone)
    try:
        verdict = group_rules.evaluate(await gw.group_rights(t.chat_id), restriction_enabled=False)
        bot, bot_detail = ("ok", "") if verdict.ready else (verdict.state, verdict.detail)
    except Exception as exc:  # noqa: BLE001  an unreachable Telegram is a warning, not a crash of the check
        bot, bot_detail = "unknown", type(exc).__name__
    try:
        wh = await gw.webhook_info()
        allowed = wh.get("allowed_updates")
        recent = bool(wh.get("last_error_date")) and (now.timestamp() - float(wh["last_error_date"])) < 3600
        if allowed and not {"message", "callback_query"} <= set(allowed):
            webhook, wh_detail = "missing_updates", "The webhook does not deliver messages and button presses, so no one can take the test. Set the webhook again."
        elif recent:
            webhook, wh_detail = "errors", str(wh.get("last_error_message", ""))[:200]
        else:
            webhook, wh_detail = ("ok", "") if wh.get("url") else ("n/a", "")
    except Exception:  # noqa: BLE001
        webhook, wh_detail = "unknown", ""
    qs = repo.test_questions(t.id)
    blocking, warnings = T.set_problems(t.kind, qs, t.question_count)
    if t.status in ("cancelled", "missed") or not qs:
        content, detail = "none", ""
    elif blocking or t.status == "draft":
        content, detail = "draft", " ".join(blocking) or t.flag_reason
    elif any("not the" in w for w in warnings):
        content, detail = "short", " ".join(warnings)
    else:
        content, detail = "ready", f"{len(qs)} question(s) ready."
    other = next((o for o in repo.live_tests(t.chat_id) if o.id != t.id and o.local_date == t.local_date), None)
    facts = T.TestFacts(t.kind, tz_ok, T.enabled(t.kind, cfg) or t.origin == "manual", _off(cfg), bot, bot_detail, webhook, wh_detail, content, detail,
                        f"A {T.LABELS_LOWER[other.kind]} is also planned for {t.local_date:%d %B}." if other else "", t.window_closes_at > t.scheduled_for)
    checks = T.evaluate_test(facts)
    status = T.plan_status(checks)
    repo.record_preflight(t.chat_id, t.kind, t.local_date, status, checks, now)
    healed = []
    for c in checks:
        a = T.alert_for(c)
        if a:
            repo.alert(a[1], a[0], t.chat_id, f"{c.label}: {c.detail} ({t.label})")
        elif c.id in T.ALERTS and c.status in ("pass", "skip"):
            healed.append(T.ALERTS[c.id][0])
    if healed:
        repo.resolve_alerts(healed, t.chat_id, "Resolved automatically: the preflight check passed.")
    repo.log(t.chat_id, "test.preflight_done", {"test": t.id, "status": status})
    return checks


# ------------------------------------------------------------------ announcements, opening and notices
def _numbers(t: TestInfo) -> tuple[int, int]:
    return int(t.plan.get("chosen") or t.question_count), t.duration_minutes


async def run_announce(repo: Any, gw: Any, job: Job, now: datetime) -> None:
    t = repo.test(int(job.payload["test_id"]))
    if _stale(t, job) or t.status in ("open", "closed"):
        return
    which = job.payload["which"]
    g = repo.group(t.chat_id)
    if g is None or g.status != "active" or not valid_timezone(g.timezone):
        return
    cfg = repo.settings(t.chat_id, now)
    if _off(cfg):
        repo.log(t.chat_id, "test.skipped_paused", {"step": which, "test": t.id})
        return
    left = (t.scheduled_for - now).total_seconds() / 3600
    if (which == "ann24" and left < T.LATE_ANNOUNCE_HOURS) or (which == "ann1" and left <= 0):
        repo.log(t.chat_id, "test.announce_too_late", {"test": t.id, "which": which})
        return
    if t.status != "ready":
        repo.alert("warning", "test_announce_skipped", t.chat_id, f"The {t.label} was not announced because its questions are not ready ({t.flag_reason or 'no questions yet'}). Fix it on the Tests page.")
        repo.log(t.chat_id, "test.announce_skipped_not_ready", {"test": t.id, "which": which})
        return
    n, minutes = _numbers(t)
    text = T.announce_text(which=which, kind=t.kind, start=t.scheduled_for, closes=t.window_closes_at, tz=_tz(g), n=n, minutes=minutes, pass_mark=t.pass_mark)
    await say(repo, gw, t, f"r{t.revision}.{which}", text)
    repo.log(t.chat_id, f"test.{which}_sent", {"test": t.id})


async def run_open(repo: Any, gw: Any, job: Job, now: datetime) -> None:
    t = repo.test(int(job.payload["test_id"]))
    manual, actor = bool(job.payload.get("manual")), job.payload.get("actor") or "bot"
    if t is None or t.status in ("cancelled", "missed", "released") or (not manual and t.revision != int(job.payload.get("rev", t.revision))):
        return
    g = repo.group(t.chat_id)
    if g is None or g.status != "active" or not valid_timezone(g.timezone):
        repo.log(t.chat_id, "test.skipped_chat_not_ready", {"test": t.id})
        return
    cfg = repo.settings(t.chat_id, now)
    if not manual and _off(cfg):
        repo.log(t.chat_id, "test.skipped_paused", {"step": "open", "test": t.id})
        return
    if now >= t.window_closes_at:
        repo.transition(t.id, T.EDITABLE_STATUSES, "missed", now)
        repo.alert("critical", "test_missed", t.chat_id, f"The {t.label} never opened: the step ran after its window had closed.")
        return
    if t.status in ("planned", "draft"):
        await build_for(repo, t, cfg, now)                                           # one more try, with whatever was taught since
        t = repo.test(t.id)
    if t.status == "ready":
        if not repo.transition(t.id, ("ready",), "open", now, opened_at=now):
            t = repo.test(t.id)
        else:
            repo.audit(actor, "cm.test.open", f"test:{t.id}", {"status": "ready"}, {"status": "open", "manual": manual})
            repo.log(t.chat_id, "test.opened", {"test": t.id, "manual": manual})
            t = repo.test(t.id)
    if t.status != "open":
        repo.transition(t.id, T.EDITABLE_STATUSES, "missed", now)
        repo.alert("critical", "test_missed", t.chat_id, f"The {t.label} did not open: it has no usable questions ({t.flag_reason or 'none were found'}). "
                   "Write the questions by hand or rebuild them on the Tests page, then press Start now.")
        repo.audit("bot", "cm.test.missed", f"test:{t.id}", None, {"reason": t.flag_reason})
        return
    if not manual and now > t.scheduled_for + timedelta(minutes=int(cfg["test.start_catchup_minutes"])):
        repo.alert("warning", "test_opened_late", t.chat_id, f"The {t.label} opened late (due {t.scheduled_for.astimezone(_zone(g)):%H:%M}). Learners can still start until its window closes.")
    n, minutes = _numbers(t)
    text = T.open_text(kind=t.kind, closes=t.window_closes_at, tz=_tz(g), n=n, minutes=minutes, pass_mark=t.pass_mark, retake=t.allow_retake)
    btn = {"text": T.BUTTON_LABEL[t.kind], "url": T.start_link(C.BOT_USERNAME, t.id)}
    await say(repo, gw, t, f"r{t.revision}.open", text, button=btn)
    repo.resolve_alerts(["test_missed", "test_content_missing", "test_announce_skipped"], t.chat_id, "Resolved automatically: the test opened.")


def _zone(g):
    from zoneinfo import ZoneInfo

    return ZoneInfo(g.timezone)


async def run_notify(repo: Any, gw: Any, job: Job, now: datetime) -> None:
    """Tell the group what an admin changed: the new time, the extension, the cancellation. Said once (the outbox key carries the revision and the time)."""
    t = repo.test(int(job.payload["test_id"]))
    if t is None:
        return
    g = repo.group(t.chat_id)
    if g is None or g.status != "active" or not valid_timezone(g.timezone):
        return
    what = job.payload["what"]
    if what == "cancelled":
        if job.payload.get("announced"):
            await say(repo, gw, t, f"r{t.revision}.cancel", T.cancel_text(t.kind, t.scheduled_for, _tz(g)))
    elif what == "moved" and t.status in T.EDITABLE_STATUSES:
        await say(repo, gw, t, f"r{t.revision}.moved", T.moved_text(t.kind, t.scheduled_for, t.window_closes_at, _tz(g)))
    elif what == "extended" and t.status in ("open", "closed"):
        await say(repo, gw, t, f"r{t.revision}.ext{int(job.payload.get('n', 1))}", T.extended_text(t.kind, t.window_closes_at, _tz(g)))


# ------------------------------------------------------------------ attempts: finishing, expiring, notices
async def _finish(repo: Any, t: TestInfo, att: AttemptInfo, status: str, now: datetime, qs: list[T.TQuestion] | None = None) -> tuple[AttemptInfo, T.Scored] | None:
    qs = qs if qs is not None else repo.test_questions(t.id)
    answers = repo.attempt_answers(att.id)
    sc = T.score_attempt(qs, answers, t.pass_mark)
    seconds = int(max(0, (min(now, att.deadline_at) - att.started_at).total_seconds()))
    new = repo.finish_attempt(att.id, status, sc, seconds, now)
    return (new, sc) if new is not None else None


async def sweep(repo: Any, gw: Any, now: datetime) -> dict[str, int]:
    """Every minute: (1) expire attempts whose timer ran out, (2) close tests whose window ended and mark unopened ones missed, (3) queue the release of a closed test."""
    out = {"expired": 0, "closed": 0, "missed": 0, "release_queued": 0, "credited": 0}
    if hasattr(repo, "beat"):                                    # Phase 9: the server was down: give open attempts and windows the lost time back
        previous = repo.beat("test.sweep", now)
        credit = outage.credit_seconds(previous, now)
        if outage.too_long(previous, now):
            repo.alert("warning", "server_outage_long", None, f"The server was silent for {int((now - previous).total_seconds() // 3600)} hours. Open attempts were NOT given the time back by themselves: "
                       "extend any test that was running on the Tests page.")
        if credit:
            out["credited"] = repo.extend_open(credit, previous, now)
            if out["credited"]:
                repo.alert("warning", "test_timers_extended", None, f"The server was silent for {int((now - previous).total_seconds() // 60)} minutes. {out['credited']} open "
                           f"attempt or window(s) were moved {credit // 60} minutes later so nobody loses time to the outage.")
    for att in repo.overdue_attempts(now):
        t = repo.test(att.test_id)
        if t is None:
            continue
        cfg = repo.settings(t.chat_id, now)
        if not T.expired(att.deadline_at, now, int(cfg[f"{t.kind}.grace_seconds"])):
            continue
        done = await _finish(repo, t, att, "expired", now)
        if done is not None:
            out["expired"] += 1
            _queue_notice(repo, t, done[0], now, stopped=False)
    for t in repo.sweepable_tests():
        cfg = repo.settings(t.chat_id, now)
        if t.status in T.EDITABLE_STATUSES and now >= t.window_closes_at:
            if repo.transition(t.id, T.EDITABLE_STATUSES, "missed", now):
                out["missed"] += 1
                repo.log(t.chat_id, "test.missed", {"test": t.id})
                if not _off(cfg):
                    repo.alert("critical", "test_missed", t.chat_id, f"The {t.label} did not take place: it was never opened. Check the questions and the pause switch on the Tests page.")
        elif t.status == "open" and now >= t.window_closes_at:
            if repo.transition(t.id, ("open",), "closed", now, closed_at=now):
                out["closed"] += 1
                repo.log(t.chat_id, "test.closed", {"test": t.id})
        t = repo.test(t.id)
        if t.status == "closed" and cfg.get("test.auto_release", True) and not _off(cfg) and not repo.in_progress_count(t.id):
            key = make_key(t.chat_id, t.local_date, f"t{t.id}r{t.revision}.release")
            if repo.enqueue(key, f"{t.kind}.release", {"test_id": t.id, "rev": t.revision, "actor": "bot"}, t.chat_id, now):
                out["release_queued"] += 1
    return out


def _queue_notice(repo: Any, t: TestInfo, att: AttemptInfo, now: datetime, stopped: bool) -> None:
    repo.enqueue(make_key(t.chat_id, t.local_date, f"t{t.id}.a{att.id}.notice"), f"{t.kind}.notice", {"attempt_id": att.id, "test_id": t.id, "stopped": stopped}, t.chat_id, now)


async def stop_now(repo: Any, t: TestInfo, now: datetime, actor: str) -> int:
    """The dashboard's Stop: no one can start any more, and every attempt still running is handed in as it stands. Returns how many were handed in."""
    repo.transition(t.id, ("open", "closed"), "closed", now, closed_at=now, window_closes_at=min(t.window_closes_at, now))
    n = 0
    t = repo.test(t.id)
    for att in repo.attempts(t.id):
        if att.status == "in_progress":
            done = await _finish(repo, t, att, "stopped", now)
            if done is not None:
                n += 1
                _queue_notice(repo, t, done[0], now, stopped=True)
    repo.log(t.chat_id, "test.stopped", {"test": t.id, "by": actor, "handed_in": n})
    return n


async def run_notice(repo: Any, gw: Any, job: Job, now: datetime) -> None:
    """The message to a learner whose attempt ended without them pressing the last button: 'Time is up', with their score when the test shows it at once."""
    att = repo.claim_notice(int(job.payload["attempt_id"]))
    if att is None:
        return                                                                       # sent already, or in doubt: never sent twice
    t = repo.test(att.test_id)
    g = repo.group(t.chat_id)
    cfg = repo.settings(t.chat_id, now)
    qs = repo.test_questions(t.id)
    sc = T.score_attempt(qs, repo.attempt_answers(att.id), t.pass_mark)
    note = T.release_note(_tz(g), t.released_at, bool(cfg.get("test.auto_release", True)), t.window_closes_at)
    text = T.timeup_text(t.kind, sc, t.pass_mark, int(cfg["mastery_threshold"]), bool(cfg.get(f"{t.kind}.instant_score")), note, bool(job.payload.get("stopped")))
    try:
        for part in R.split_message(text):
            await gw.send_text(att.learner_id, part)
    except Exception as exc:  # noqa: BLE001
        kind = classify(exc)
        if kind == "rejected":
            repo.mark_notice(att.id, "unreachable", now)
            return
        if kind == "ambiguous":
            repo.mark_notice(att.id, "unconfirmed", now)
            return
        repo.mark_notice(att.id, "", now)
        raise
    repo.mark_notice(att.id, "sent", now)


# ------------------------------------------------------------------ release
def _finals(repo: Any, t: TestInfo) -> list[T.Final]:
    out = []
    for a in repo.attempts(t.id):
        if a.status in T.FINAL_ATTEMPT:
            out.append(T.Final(a.learner_id, a.id, a.username, a.score or 0.0, bool(a.passed), a.seconds_taken, a.submitted_at, repo.attempt_answers(a.id)))
    return out


async def release_test(repo: Any, gw: Any, test_id: int, now: datetime, actor: str = "bot") -> dict:
    """Close the books on a test. Every step is safe to repeat: a crash half-way is finished by running it again."""
    t = repo.test(test_id)
    if t is None or t.status != "closed":
        return {"skipped": True}
    if repo.in_progress_count(t.id):
        raise Blocked("attempts are still in progress")
    g = repo.group(t.chat_id)
    cfg = repo.settings(t.chat_id, now)
    threshold, minimum = int(cfg["mastery_threshold"]), int(cfg["min_responders"])
    qs = repo.test_questions(t.id)
    attempts = [a for a in repo.attempts(t.id) if a.status in T.FINAL_ATTEMPT]
    scored = {a.id: T.score_attempt(qs, repo.attempt_answers(a.id), t.pass_mark) for a in attempts}
    repo.save_scores(t.id, scored, now)                                              # what is stored is exactly what the rules say
    finals = _finals(repo, t)
    counting = T.pick_finals(finals)
    rv = T.analyse_test(qs, counting, threshold=threshold, min_responders=minimum, pass_mark=t.pass_mark)
    tapped, started = repo.request_counts(t.id)
    record = T.review_record(rv, tapped, started, t.kind, t.pass_mark)
    weak = [c for c, _n, _ok, _w in rv.weak]
    repo.save_results(t.id, record, weak, now)
    by_attempt = {a.id: {"answered": s.answered, "correct": s.correct, "by_concept": {c: [v["answers"], v["correct"]] for c, v in s.concepts.items() if v["answers"]}} for a, s in
                  ((a, scored[a.id]) for a in attempts)}
    repo.record_learner_stats(t.id, by_attempt, threshold, now)
    if t.kind == "exam" and weak:                                                    # "results adjust the topics of the next cycle": the lesson chooser reads these flags
        reason = f"weak in the examination of {t.local_date:%d %B %Y}"
        for c in weak:
            repo.flag_concept(t.chat_id, c, reason, None, now)
    ranked = T.ranking(counting)
    mode = str(cfg.get("test.leaderboard", "names"))
    if g is not None and g.status == "active" and valid_timezone(g.timezone) and not cfg.get("paused"):
        qmap = {q.id: q for q in qs}
        missed = [qmap[s.id] for s in sorted((s for s in rv.questions.values() if s.answers and s.correct < s.answers),
                                              key=lambda s: (s.correct / s.answers, -s.answers, s.id))[:int(cfg.get("assignment.review_questions", 3))]] if not rv.small_sample else []
        text = T.group_summary_text(kind=t.kind, label=f"{t.local_date:%A} {t.local_date.day} {t.local_date:%B}", rv=rv, requested=tapped, pass_mark=t.pass_mark, threshold=threshold,
                                    min_responders=minimum, missed=missed, ranked=ranked, mode=mode, size=int(cfg.get("test.leaderboard_size", 10)))
        await say(repo, gw, t, "summary", text)
    for a in attempts:
        if a.answered + a.skipped > 0 or a.status != "in_progress":
            repo.enqueue(make_key(t.chat_id, t.local_date, f"t{t.id}.res.{a.id}"), f"{t.kind}.result", {"attempt_id": a.id, "test_id": t.id}, t.chat_id, now)
    repo.transition(t.id, ("closed",), "released", now, released_at=now)
    repo.log(t.chat_id, "test.released", {"test": t.id, "participants": rv.participants, "weak": len(weak), "by": actor})
    repo.audit(actor, "cm.test.release", f"test:{t.id}", {"status": "closed"}, {"status": "released", "participants": rv.participants, "weak": weak[:10]})
    return {"participants": rv.participants, "weak": weak}


async def run_release(repo: Any, gw: Any, job: Job, now: datetime) -> None:
    await release_test(repo, gw, int(job.payload["test_id"]), now, job.payload.get("actor") or "bot")


async def run_result(repo: Any, gw: Any, job: Job, now: datetime, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
    """One learner's private report. Claimed before it is sent; a learner who blocked the bot is 'unreachable' (normal); a timeout is 'unconfirmed' and NOT sent again."""
    att = repo.claim_result(int(job.payload["attempt_id"]))
    if att is None:
        return
    t = repo.test(att.test_id)
    cfg = repo.settings(t.chat_id, now)
    qs = repo.test_questions(t.id)
    qmap = {q.id: q for q in qs}
    answers = repo.attempt_answers(att.id)
    sc = T.score_attempt(qs, answers, t.pass_mark)
    counting = T.pick_finals(_finals(repo, t))
    ranked = T.ranking(counting)
    threshold = int(cfg["mastery_threshold"])
    strong, weak = R.strengths_weaknesses({c: (v["total"], v["correct"]) for c, v in sc.concepts.items()}, threshold) if t.kind == "exam" else ([], [])
    mocks = repo.mock_history(t.chat_id, att.learner_id, *T.cycle_of(t.kind, t.local_date, cfg)) if t.kind == "exam" else []
    text = T.private_report_text(kind=t.kind, label=f"{t.local_date:%d %B %Y}", s=sc, pass_mark=t.pass_mark, seconds=att.seconds_taken, questions=qmap, answers=answers, threshold=threshold,
                                 place=T.rank_of(ranked, att.learner_id), show_place=str(cfg.get("test.leaderboard", "names")) != "off", mocks=mocks, strong=strong, weak=weak)
    try:
        parts = R.split_message(text)
        for n, part in enumerate(parts):
            await gw.send_text(att.learner_id, part)
            if n < len(parts) - 1:
                await sleep(RESULT_PAUSE_SECONDS)
    except Exception as exc:  # noqa: BLE001
        kind = classify(exc)
        if kind == "rejected":
            repo.mark_result(att.id, "unreachable", now)
            repo.log(t.chat_id, "test.result_unreachable", {"test": t.id})
            return
        if kind == "ambiguous":
            repo.mark_result(att.id, "unconfirmed", now)
            repo.alert("warning", "test_result_unconfirmed", t.chat_id, "A private test result may not have reached a learner (a timeout while sending). It was not sent again.")
            return
        repo.mark_result(att.id, "", now)
        raise
    repo.mark_result(att.id, "sent", now)


# ------------------------------------------------------------------ the learner's side (the bot sends what these return)
@dataclass(frozen=True)
class Msg:
    text: str
    question_id: int | None = None
    options: tuple = ()
    skippable: bool = False


@dataclass(frozen=True)
class Out:
    kind: str       # ok | unknown | cancelled | not_open | closed | not_member | already | stale | use_buttons | too_long | saved | finished | expired | none
    messages: tuple = ()
    edit: Msg | None = None
    test_id: int | None = None
    chat_id: int | None = None


def _qmsg(repo: Any, t: TestInfo, att: AttemptInfo, qs: list[T.TQuestion], pos: int, now: datetime) -> Msg:
    q = qs[pos]
    return Msg(T.question_text(pos, len(qs), q, T.seconds_left(att.deadline_at, now), t.kind == "exam"), q.id, q.options, True)


def _note(t: TestInfo, cfg: dict, tz: str) -> str:
    return T.release_note(tz, t.released_at, bool(cfg.get("test.auto_release", True)), t.window_closes_at)


def _finished_out(repo: Any, t: TestInfo, att: AttemptInfo, sc: T.Scored, now: datetime, edit: Msg | None, expired: bool) -> Out:
    cfg = repo.settings(t.chat_id, now)
    instant = bool(cfg.get(f"{t.kind}.instant_score"))
    note = _note(t, cfg, repo.chat_timezone(t.chat_id))
    threshold = int(cfg["mastery_threshold"])
    if expired:
        text = T.timeup_text(t.kind, sc, t.pass_mark, threshold, instant, note, False)
        return Out("expired", (Msg(text),), edit, t.id, t.chat_id)
    text = T.finished_text(t.kind, sc, t.pass_mark, att.seconds_taken, threshold, instant, note)
    return Out("finished", (Msg(text),), edit, t.id, t.chat_id)


async def tap(repo: Any, test_id: int, learner_id: int, username: str | None, now: datetime, member: bool | None = True) -> Out:
    """A learner opened the link. Returns what to send them: the introduction and the next question. `member` is False only when Telegram said they are not in the group;
    None (could not check) lets them through."""
    t = repo.test(test_id)
    if t is None or t.status in ("missed",):
        return Out("unknown", (Msg(T.UNKNOWN_TEXT),))
    if t.status == "cancelled":
        return Out("cancelled", (Msg(T.CANCELLED_TEXT),), test_id=t.id)
    if member is False:
        return Out("not_member", (Msg(T.NOT_MEMBER_TEXT),), test_id=t.id)
    cfg = repo.settings(t.chat_id, now)
    qs = repo.test_questions(t.id)
    mine = repo.latest_attempt(t.id, learner_id)
    if mine is not None and mine.status == "in_progress":
        if T.expired(mine.deadline_at, now, int(cfg[f"{t.kind}.grace_seconds"])):
            done = await _finish(repo, t, mine, "expired", now, qs)
            if done is None:
                return Out("already", (Msg(T.ALREADY_TEXT),), test_id=t.id, chat_id=t.chat_id)
            return _finished_out(repo, t, done[0], done[1], now, None, True)
        if mine.cursor >= len(qs):
            return Out("already", (Msg(T.ALREADY_TEXT),), test_id=t.id, chat_id=t.chat_id)
        intro = T.intro_text(kind=t.kind, n=len(qs), minutes=t.duration_minutes, pass_mark=t.pass_mark, sections=[], returning=True, done=mine.cursor,
                             left_seconds=T.seconds_left(mine.deadline_at, now))
        return Out("ok", (Msg(intro), _qmsg(repo, t, mine, qs, mine.cursor, now)), None, t.id, t.chat_id)
    state = T.start_state(t.status, now, t.scheduled_for, t.window_closes_at)
    if state == "not_open":
        return Out("not_open", (Msg(T.not_open_text(t.kind, t.scheduled_for, repo.chat_timezone(t.chat_id))),), test_id=t.id)
    if state != "ok" or not qs:
        return Out("closed", (Msg(T.CLOSED_TEXT),), test_id=t.id, chat_id=t.chat_id)
    if mine is not None and mine.attempt_no >= T.attempts_allowed(t.allow_retake, tuple(t.retake_learners), learner_id):
        return Out("already", (Msg(T.ALREADY_TEXT),), test_id=t.id, chat_id=t.chat_id)
    repo.request(t.id, learner_id, username, now)
    att = repo.create_attempt(t, learner_id, username, now)
    if att is None:
        return Out("already", (Msg(T.ALREADY_TEXT),), test_id=t.id, chat_id=t.chat_id)
    sections = list(dict.fromkeys(q.section for q in qs))
    intro = T.intro_text(kind=t.kind, n=len(qs), minutes=t.duration_minutes, pass_mark=t.pass_mark, sections=sections, returning=False, done=0, left_seconds=0)
    return Out("ok", (Msg(intro), _qmsg(repo, t, att, qs, 0, now)), None, t.id, t.chat_id)


async def answer(repo: Any, learner_id: int, now: datetime, *, question_id: int | None = None, option_index: int | None = None, text: str | None = None, skip: bool = False) -> Out:
    """One answer, from a button (question_id and option_index, or skip) or from typed text (the question being asked). Marked at once by its marking rule and stored;
    the next question follows. A question can be answered once; an old button does nothing. An answer after the timer ends the attempt."""
    tid = repo.question_test(question_id) if question_id is not None else None
    att = repo.latest_attempt(tid, learner_id) if tid is not None else repo.current_attempt(learner_id)
    if att is None or att.status != "in_progress":
        return Out("none") if att is None else Out("already", (Msg(T.ALREADY_TEXT),), test_id=att.test_id)
    t = repo.test(att.test_id)
    if t is None or t.status in ("cancelled", "missed"):
        return Out("cancelled", (Msg(T.CANCELLED_TEXT),), test_id=att.test_id)
    cfg = repo.settings(t.chat_id, now)
    qs = repo.test_questions(t.id)
    if T.expired(att.deadline_at, now, int(cfg[f"{t.kind}.grace_seconds"])):
        done = await _finish(repo, t, att, "expired", now, qs)
        return _finished_out(repo, t, done[0], done[1], now, None, True) if done else Out("already", (Msg(T.ALREADY_TEXT),), test_id=t.id)
    if att.cursor >= len(qs):
        return Out("already", (Msg(T.ALREADY_TEXT),), test_id=t.id)
    q = qs[att.cursor]
    if question_id is not None and q.id != question_id:
        return Out("stale", (Msg(T.STALE_TEXT),), test_id=t.id)
    if skip:
        given, skipped = None, True
    elif text is not None:
        if q.options:
            return Out("use_buttons", (Msg(T.USE_BUTTONS_TEXT), _qmsg(repo, t, att, qs, att.cursor, now)), test_id=t.id)
        given = " ".join(text.split())
        if len(given) > AR.ANSWER_MAX:
            return Out("too_long", (Msg(T.TOO_LONG_TEXT),), test_id=t.id)
        skipped = False
    else:
        if option_index is None or not q.options or not 0 <= option_index < len(q.options):
            return Out("stale", (Msg(T.STALE_TEXT),), test_id=t.id)
        given, skipped = q.options[option_index], False
    ok = False if skipped else AR.mark(q, given)
    new = repo.record_answer(att.id, q, given, ok, skipped, len(qs), now)
    if new is None:                                                                  # answered a moment ago (a double tap)
        return Out("stale", (Msg(T.STALE_TEXT),), test_id=t.id)
    edit = Msg(T.answered_text(q.position, len(qs), q, given))
    if new.cursor >= len(qs):
        done = await _finish(repo, t, new, "submitted", now, qs)
        if done is None:
            return Out("already", (Msg(T.ALREADY_TEXT),), edit, t.id)
        return _finished_out(repo, t, done[0], done[1], now, edit, False)
    return Out("saved", (_qmsg(repo, t, new, qs, new.cursor, now),), edit, t.id, t.chat_id)


# ------------------------------------------------------------------ the hook that steers the next lessons
async def review_extra(repo: Any, gw: Any, chat_id: int, day: date, now: datetime) -> list[str]:
    """Phase 4's morning review asks every extra source for weak concepts. A released test's weak concepts steer the topic of the next class once."""
    if not supported(repo):
        return []
    return repo.test_weak_for_day(chat_id, day)


def register() -> None:
    if review_extra not in class_flow.HOOKS.review_extras:
        class_flow.HOOKS.review_extras.append(review_extra)


def unregister() -> None:
    if review_extra in class_flow.HOOKS.review_extras:
        class_flow.HOOKS.review_extras.remove(review_extra)


# ------------------------------------------------------------------ handlers for the job runner
def make_handlers(repo_cm: Callable[[], Any], gw: Any, now_fn: Callable[[], datetime],
                  sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> dict[str, Callable[[Job], Awaitable[None]]]:
    def guarded(fn, label: str):
        async def handler(job: Job) -> None:
            with repo_cm() as repo:
                try:
                    if fn is run_result:
                        await fn(repo, gw, job, now_fn(), sleep)
                    else:
                        await fn(repo, gw, job, now_fn())
                except Exception as exc:  # noqa: BLE001
                    if job.attempts > MAX_RETRIES:
                        repo.alert("warning" if label in ("result", "notice") else "critical", f"test_{label}_failed", job.chat_id,
                                   f"The test step '{label}' failed {job.attempts} times: {type(exc).__name__}: {str(exc)[:200]}")
                    raise
        return handler

    steps = {"prepare": run_prepare, "pre": run_preflight, "announce": run_announce, "open": run_open, "notify": run_notify, "release": run_release,
             "result": run_result, "notice": run_notice}
    return {f"{k}.{name}": guarded(fn, name) for k in T.KINDS for name, fn in steps.items()}


def job_kinds() -> list[str]:
    return [f"{k}.{n}" for k in T.KINDS for n in ("prepare", "pre", "announce", "open", "notify", "release", "result", "notice")]
