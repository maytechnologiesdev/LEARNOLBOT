"""Phase 5 flow: the take-away assignment and the next-day review.

    class closes (Phase 4 reconciler) --after_class--> {chat}:{date}:asg.create       (job)   build the assignment, post "Get take-away assignment"
    a learner taps the button          --/start asg_N--> tap()                          (bot)   request recorded, first question sent privately
    a learner answers                                    answer()                       (bot)   marked at once, stored, next question sent
    05:00 review (Phase 4 hook)        --review hook---> review_assignment()            (job)   close, mark, analyse, post the group review, queue results
                                                         {chat}:{date}:asg{N}.res.{learner}     one private result per submitter (job)
                                       <---------------- the weak concepts, which steer today's topic

Like the other flows this holds DECISIONS and ORDER only; it talks to an `AssignRepo` (SQL in assign_store.py, memory in the tests) and a
gateway, and never imports SQLAlchemy or aiogram.

Never twice: one assignment per class session (a unique key); the button and the group review go through the session outbox (one row per
message); a private result is claimed before it is sent and, if the bot loses track of it, marked 'unconfirmed' and NOT sent again; the
learner's statistics are added once (a stamp on the submission); a learner can answer a question once. A crash anywhere is repaired by running the
step again, because every step looks at what already exists first.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Protocol

from app.cm import assign_rules as AR
from app.cm import class_flow
from app.cm import constants as C
from app.cm import session_flow as sflow
from app.cm import session_rules as R
from app.cm.channel_flow import classify
from app.cm.constants import MAX_RETRIES
from app.cm.jobs import Job, make_key

KIND_CREATE, KIND_RESULT, KIND_REVIEW = "assign.create", "assign.result", "assign.review"
RESULT_PAUSE_SECONDS = 0.1                         # between the parts of one private message; the job engine spaces the learners themselves


@dataclass(frozen=True)
class AssignInfo:
    id: int
    session_id: int
    chat_id: int
    day: date
    question_count: int
    status: str                                    # draft | open | reviewed | cancelled
    accuracy: float | None
    plan: dict
    regenerated: int
    button_posts: int
    button_posted_at: datetime | None
    closed_at: datetime | None
    reviewed_at: datetime | None
    review: dict
    weak_concepts: tuple[str, ...]
    used_for_day: date | None
    flag_reason: str = ""


@dataclass(frozen=True)
class SubInfo:
    id: int
    assignment_id: int
    learner_id: int
    status: str                                    # in_progress | submitted | reviewed
    cursor: int
    answered: int
    correct: int
    incorrect: int
    skipped: int
    result_status: str = ""
    stats_recorded: bool = False


@dataclass(frozen=True)
class Inputs:
    """What the class left behind, for building the assignment. No learner appears in any of it."""
    topic: str
    questions: list[dict]                          # the class's closed questions: {concept, attempt, text, responders, correct}
    asked: frozenset[str]                          # normalised texts of every question the class asked
    flagged: frozenset[str]                        # normalised concepts flagged for revision
    dropped: list[dict]                            # sections unfinished twice: {title, concepts[]}
    practice: list[dict]                           # the taught lessons' practice banks
    plan: dict                                     # the session plan (sections of concepts)


class AssignRepo(Protocol):
    """session_flow.SessionRepo (sessions, outbox, jobs, alerts, audit) and class_flow.ClassRepo, plus these."""
    assignments_supported: bool

    def assign(self, assignment_id: int) -> AssignInfo | None: ...
    def assign_by_session(self, session_id: int) -> AssignInfo | None: ...
    def assign_inputs(self, session_id: int) -> Inputs | None: ...
    def create_assignment(self, session: Any, count: int, accuracy: float | None, plan: dict, questions: list[dict], status: str, now: datetime, actor: str) -> tuple[int, bool]: ...
    def replace_questions(self, assignment_id: int, count: int, accuracy: float | None, plan: dict, questions: list[dict], status: str, now: datetime) -> None: ...
    def assign_questions(self, assignment_id: int) -> list[AR.AQuestion]: ...
    def mark_button_posted(self, assignment_id: int, now: datetime) -> None: ...
    def open_assignments(self, chat_id: int, before: date) -> list[AssignInfo]: ...
    def close_assignment(self, assignment_id: int, now: datetime) -> None: ...
    def review_data(self, assignment_id: int) -> dict: ...
    def save_marks(self, assignment_id: int, marks: dict[tuple[int, int], bool], now: datetime) -> None: ...
    def save_review(self, assignment_id: int, record: dict, weak: list[str], now: datetime) -> None: ...
    def record_learner_stats(self, assignment_id: int, results: dict[int, dict], threshold: int, now: datetime) -> int: ...
    def mark_reviewed(self, assignment_id: int, now: datetime) -> None: ...
    def weak_for_day(self, chat_id: int, day: date) -> list[str]: ...
    def pending_results(self, assignment_id: int) -> list[int]: ...
    def claim_result(self, submission_id: int) -> tuple[SubInfo, dict] | None: ...
    def mark_result(self, submission_id: int, status: str, now: datetime, error: str = "") -> None: ...
    # the learner's side
    def request(self, assignment_id: int, learner_id: int, username: str | None, now: datetime) -> bool: ...
    def mark_delivered(self, assignment_id: int, learner_id: int, now: datetime, error: str = "") -> None: ...
    def submission(self, assignment_id: int, learner_id: int, create: bool, now: datetime) -> SubInfo | None: ...
    def question_assignment(self, question_id: int) -> int | None: ...
    def current_submission(self, learner_id: int) -> SubInfo | None: ...
    def record_answer(self, submission_id: int, question: AR.AQuestion, answer: str | None, correct: bool, skipped: bool, total: int, now: datetime) -> SubInfo | None: ...


def supported(repo: Any) -> bool:
    """The Phase 4 tests use repositories that know nothing of assignments; the hooks do nothing for them."""
    return bool(getattr(repo, "assignments_supported", False))


def _off(cfg: dict) -> bool:
    return bool(cfg.get("paused")) or bool(cfg.get("assignment.paused"))


# ------------------------------------------------------------------ building an assignment
def build(inp: Inputs, cfg: dict, seed: str) -> tuple[list[dict], dict, int, float | None]:
    """(questions, the plan record, the size asked for, the class's accuracy). Pure."""
    _, _, acc = AR.class_accuracy(inp.questions)
    table = cfg.get("assignment_table") or AR.DEFAULT_TABLE
    count, band, fallback = AR.size_for(table, acc, float(cfg["mastery_threshold"]))
    order = [c["name"] for s in inp.plan.get("sections", []) for c in s["concepts"]]
    dropped_names = [n for d in inp.dropped for n in d.get("concepts", [])]
    weights = AR.concept_weights(inp.questions, set(inp.flagged), dropped_names, order)
    if not weights:                                                    # nothing was measured: every concept of the lesson is a candidate
        weights = AR.concept_weights([], set(inp.flagged), list(dict.fromkeys(order)), order)
    pool = AR.build_pool(inp.plan, set(inp.asked), inp.practice)
    chosen, info = AR.select_set(count, weights, pool, seed)
    info.update({"topic": inp.topic, "sizing": {"accuracy": None if acc is None else round(acc, 1), "band_min_pct": band, "fallback": fallback, "count": count},
                 "summary": AR.summary_of_dropped(inp.dropped, inp.plan)})
    return chosen, info, count, acc


async def after_class_hook(repo: Any, gw: Any, cd: Any, s: Any, outcome: str, now: datetime) -> None:
    """Phase 4 calls this once a class is closed as done or unfinished. The work is a keyed job, so a failure is retried and never lost."""
    if not supported(repo) or repo.assign_by_session(s.id) is not None:
        return
    cfg = repo.settings(cd.chat_id, now)
    if _off(cfg):
        repo.log(cd.chat_id, "assign.skipped_paused", {"session": s.id})
        return
    repo.enqueue(make_key(cd.chat_id, cd.day, "asg.create"), KIND_CREATE, {"date": cd.day.isoformat(), "session_id": s.id, "outcome": outcome}, cd.chat_id, now)


def queue_create(repo_enqueue: Callable[..., bool], chat_id: int, day: date, session_id: int, now: datetime, actor: str) -> str:
    """The dashboard's Create now: the same job, under a new key, for a class that has none (it still never makes a second assignment)."""
    key = make_key(chat_id, day, f"asg.create.m{int(now.timestamp())}")
    repo_enqueue(key, KIND_CREATE, {"date": day.isoformat(), "session_id": session_id, "manual": True, "actor": actor}, chat_id, now)
    return key


async def run_create(repo: Any, gw: Any, job: Job, now: datetime) -> None:
    sid, actor = int(job.payload["session_id"]), job.payload.get("actor") or "bot"
    s = repo.session(sid)
    if s is None:
        return
    cfg = repo.settings(s.chat_id, now)
    if _off(cfg) and not job.payload.get("manual"):
        repo.log(s.chat_id, "assign.skipped_paused", {"session": sid})
        return
    a = repo.assign_by_session(sid)
    if a is None:
        inp = repo.assign_inputs(sid)
        if inp is None:
            return
        chosen, info, count, acc = build(inp, cfg, f"{s.chat_id}:{s.day}:{sid}")
        status = "open" if chosen else "draft"
        aid, created = repo.create_assignment(s, count, acc, info, chosen, status, now, actor)
        a = repo.assign(aid)
        if created:
            repo.log(s.chat_id, "assign.created", {"assignment": aid, "session": sid, "asked": count, "made": len(chosen), "by": actor})
            repo.audit(actor, "cm.assignment.create", f"assignment:{aid}", None, {"session": sid, "asked": count, "made": len(chosen)})
    _alerts_for(repo, a, now)
    if a.status == "open" and a.button_posted_at is None:
        await post_button(repo, gw, a, s, cfg, now)


def _alerts_for(repo: Any, a: AssignInfo, now: datetime) -> None:
    n = int(a.plan.get("chosen", 0))
    if n == 0:
        repo.alert("warning", "assignment_empty", a.chat_id,
                   f"The take-away assignment for {a.day:%d %B %Y} has no questions, so no button was posted. The lesson has no practice questions and the class left "
                   "no spare questions. Add practice questions to the lesson, or write the assignment on the Assignments page.")
        return
    repo.resolve_alerts(["assignment_empty"], a.chat_id, "Resolved automatically: an assignment with questions exists.")
    short = int(a.plan.get("shortfall", 0))
    if short:
        repo.alert("warning", "assignment_short", a.chat_id,
                   f"The take-away for {a.day:%d %B %Y} has {n} question(s), not the {a.question_count} the size table asks for: the lesson holds too few practice "
                   "questions. Add more to the lesson, or edit the assignment on the Assignments page.")
    else:
        repo.resolve_alerts(["assignment_short"], a.chat_id, "Resolved automatically: the assignment has the full number of questions.")


async def post_button(repo: Any, gw: Any, a: AssignInfo, s: Any, cfg: dict, now: datetime) -> None:
    concepts = [c["concept"] for c in a.plan.get("concepts", []) if c.get("questions")]
    summarised = [x["title"] for x in a.plan.get("summary", []) if x.get("title")]
    text = AR.button_text(topic=a.plan.get("topic") or s.title, count=int(a.plan.get("chosen", 0)), concepts=concepts, summarised=summarised, review_clock=cfg.get("schedule.group.review"))
    btn = {"text": AR.BUTTON_LABEL, "url": AR.start_link(C.BOT_USERNAME, a.id)}
    await sflow.say(repo, gw, s, f"takeaway.a{a.id}.p{a.button_posts}", text, lambda: now, button=btn)
    repo.mark_button_posted(a.id, now)
    repo.log(a.chat_id, "assign.button_posted", {"assignment": a.id, "post": a.button_posts})


# ------------------------------------------------------------------ the learner's side (the bot sends what these return)
@dataclass(frozen=True)
class Msg:
    text: str
    question_id: int | None = None
    options: tuple[str, ...] = ()
    skippable: bool = False


@dataclass(frozen=True)
class Out:
    kind: str       # ok | unknown | closed | not_open | not_member | already | stale | use_buttons | too_long | saved | finished | none
    messages: tuple[Msg, ...] = ()
    edit: Msg | None = None                         # the answered question, rewritten with the learner's answer (no buttons)
    assignment_id: int | None = None
    chat_id: int | None = None


def _q_msg(pos: int, total: int, q: AR.AQuestion) -> Msg:
    return Msg(AR.question_text(pos, total, q), q.id, q.options, True)


def tap(repo: Any, assignment_id: int, learner_id: int, username: str | None, now: datetime, member: bool | None = True) -> Out:
    """A learner opened the link. Returns what to send them: the introduction and the next question. `member` is False only when Telegram
    said they are not in the group; None (could not check) lets them through."""
    a = repo.assign(assignment_id)
    if a is None or a.status == "cancelled":
        return Out("unknown", (Msg(AR.UNKNOWN_TEXT),))
    if a.status == "draft":
        return Out("not_open", (Msg(AR.NOT_OPEN_TEXT),), assignment_id=a.id)
    if member is False:
        return Out("not_member", (Msg(AR.NOT_MEMBER_TEXT),), assignment_id=a.id)
    if a.closed_at is not None or a.status == "reviewed":
        return Out("closed", (Msg(AR.CLOSED_TEXT),), assignment_id=a.id)
    qs = repo.assign_questions(a.id)
    repo.request(a.id, learner_id, username, now)
    sub = repo.submission(a.id, learner_id, True, now)
    if sub.status != "in_progress":
        return Out("already", (Msg(AR.ALREADY_TEXT),), assignment_id=a.id, chat_id=a.chat_id)
    if sub.cursor >= len(qs):                                         # the questions were replaced by fewer: nothing is left to ask
        return Out("already", (Msg(AR.ALREADY_TEXT),), assignment_id=a.id, chat_id=a.chat_id)
    intro = AR.intro_text(topic=a.plan.get("topic", ""), count=len(qs), concepts=[c["concept"] for c in a.plan.get("concepts", []) if c.get("questions")],
                          summary=a.plan.get("summary", []), returning=sub.cursor > 0 or sub.answered > 0, done=sub.cursor)
    return Out("ok", (Msg(intro), _q_msg(sub.cursor, len(qs), qs[sub.cursor])), assignment_id=a.id, chat_id=a.chat_id)


def answer(repo: Any, learner_id: int, now: datetime, *, question_id: int | None = None, option_index: int | None = None, text: str | None = None,
           skip: bool = False) -> Out:
    """One answer, from a button (question_id and option_index, or skip) or from typed text (the question being asked). Marked at once by its
    marking rule and stored; the next question follows. A question can be answered once; an old button does nothing."""
    aid = repo.question_assignment(question_id) if question_id is not None else None
    sub = repo.submission(aid, learner_id, False, now) if aid is not None else repo.current_submission(learner_id)
    if sub is None:
        return Out("none")
    a = repo.assign(sub.assignment_id)
    if a is None or a.status != "open" or a.closed_at is not None:
        return Out("closed", (Msg(AR.CLOSED_TEXT),), assignment_id=sub.assignment_id)
    if sub.status != "in_progress":
        return Out("already", (Msg(AR.ALREADY_TEXT),), assignment_id=a.id)
    qs = repo.assign_questions(a.id)
    if sub.cursor >= len(qs):
        return Out("already", (Msg(AR.ALREADY_TEXT),), assignment_id=a.id)
    q = qs[sub.cursor]
    if question_id is not None and q.id != question_id:
        return Out("stale", (Msg(AR.STALE_TEXT),), assignment_id=a.id)
    if skip:
        given, skipped = None, True
    elif text is not None:
        if q.options:
            return Out("use_buttons", (Msg(AR.USE_BUTTONS_TEXT), _q_msg(sub.cursor, len(qs), q)), assignment_id=a.id)
        given = " ".join(text.split())
        if len(given) > AR.ANSWER_MAX:
            return Out("too_long", (Msg(AR.TOO_LONG_TEXT),), assignment_id=a.id)
        skipped = False
    else:
        if option_index is None or not q.options or not 0 <= option_index < len(q.options):
            return Out("stale", (Msg(AR.STALE_TEXT),), assignment_id=a.id)
        given, skipped = q.options[option_index], False
    ok = False if skipped else AR.mark(q, given)
    new = repo.record_answer(sub.id, q, given, ok, skipped, len(qs), now)
    if new is None:                                                   # this question was answered a moment ago (a double tap)
        return Out("stale", (Msg(AR.STALE_TEXT),), assignment_id=a.id)
    edit = Msg(AR.answered_text(q.position, len(qs), q, given))
    if new.status != "in_progress":
        clock = repo.settings(a.chat_id, now).get("schedule.group.review")
        return Out("finished", (Msg(AR.finished_text(new.answered, len(qs), clock)),), edit, a.id, a.chat_id)
    return Out("saved", (_q_msg(new.cursor, len(qs), qs[new.cursor]),), edit, a.id, a.chat_id)


# ------------------------------------------------------------------ the review
def _answers_by_learner(rows: list[tuple[int, int, str | None, bool]]) -> dict[int, dict[int, str | None]]:
    out: dict[int, dict[int, str | None]] = {}
    for learner, qid, ans, skipped in rows:
        out.setdefault(learner, {})[qid] = None if skipped else ans
    return out


async def review_assignment(repo: Any, gw: Any, assignment_id: int, now: datetime, actor: str = "bot") -> dict:
    """Close the assignment and review it. Every step is safe to repeat: a crash half-way is finished by running it again."""
    a = repo.assign(assignment_id)
    if a is None or a.status != "open":
        return {"skipped": True}
    cfg = repo.settings(a.chat_id, now)
    threshold, minimum = int(cfg["mastery_threshold"]), int(cfg["min_responders"])
    repo.close_assignment(a.id, now)                                              # no more answers; unfinished work counts as handed in
    qs = repo.assign_questions(a.id)
    data = repo.review_data(a.id)
    rv = AR.analyse(qs, data["answers"], threshold=threshold, min_responders=minimum)
    marks = {(learner, qid): ok for learner, me in rv.learners.items() for qid, ok in me["mark"].items()}
    repo.save_marks(a.id, marks, now)                                              # what is stored is exactly what the rules say
    record = AR.review_record(rv, data["tapped"], data["started"], data["finished"], data["partial"])
    weak = [c for c, _n, _ok in rv.weak]
    repo.save_review(a.id, record, weak, now)
    repo.record_learner_stats(a.id, {l: {"answered": me["answered"], "correct": me["correct"], "by_concept": me["by_concept"]} for l, me in rv.learners.items()}, threshold, now)
    s = repo.session(a.session_id)
    summarised = [x["title"] for x in a.plan.get("summary", []) if x.get("title")]
    if cfg.get("assignment.group_review", True) and s is not None and data["tapped"] + data["started"] > 0 and not (cfg.get("paused")):
        qmap = {q.id: q for q in qs}
        missed = [qmap[x.id] for x in AR.most_missed(rv, int(cfg.get("assignment.review_questions", 3)))] if rv.submitters >= 1 else []
        text = AR.group_review_text(topic=a.plan.get("topic") or (s.title if s else ""), rv=rv, tapped=data["tapped"], finished=data["finished"], partial=data["partial"],
                                    missed=missed, threshold=threshold, min_responders=minimum, summarised=summarised)
        await sflow.say(repo, gw, s, f"review.a{a.id}", text, lambda: now)
    if cfg.get("assignment.private_results", True):
        for sub_id in repo.pending_results(a.id):
            repo.enqueue(make_key(a.chat_id, a.day, f"asg{a.id}.res.{sub_id}"), KIND_RESULT, {"submission_id": sub_id}, a.chat_id, now)
    repo.mark_reviewed(a.id, now)
    repo.log(a.chat_id, "assign.reviewed", {"assignment": a.id, "submitters": rv.submitters, "weak": len(weak), "by": actor})
    repo.audit(actor, "cm.assignment.review", f"assignment:{a.id}", None, {"submitters": rv.submitters, "weak": weak[:10]})
    return {"submitters": rv.submitters, "weak": weak}


async def review_hook(repo: Any, gw: Any, chat_id: int, day: date, now: datetime) -> list[str]:
    """The 05:00 review (Phase 4 calls this). Reviews every assignment still open from an earlier day, then returns the weak concepts that
    steer today's topic. Repeating it the same day returns the same list."""
    if not supported(repo):
        return []
    cfg = repo.settings(chat_id, now)
    if not _off(cfg):
        for a in repo.open_assignments(chat_id, day):
            try:
                await review_assignment(repo, gw, a.id, now)
            except Exception as exc:  # noqa: BLE001  one assignment's failure must not stop the morning's topic
                repo.alert("warning", "assignment_review_failed", chat_id, f"The review of the assignment for {a.day:%d %B %Y} failed: {type(exc).__name__}: {str(exc)[:200]}. "
                           "Press Run the review now on the Assignments page.")
            else:
                repo.resolve_alerts(["assignment_review_failed"], chat_id, "Resolved automatically: the review ran.")
    return repo.weak_for_day(chat_id, day)


async def run_review_job(repo: Any, gw: Any, job: Job, now: datetime) -> None:
    """The dashboard's Run the review now."""
    await review_assignment(repo, gw, int(job.payload["assignment_id"]), now, job.payload.get("actor") or "admin")


# ------------------------------------------------------------------ one private result
async def run_result(repo: Any, gw: Any, job: Job, now: datetime, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
    claimed = repo.claim_result(int(job.payload["submission_id"]))
    if claimed is None:
        return                                                                    # sent already, or in doubt: never sent twice
    sub, ctx = claimed
    qs = {q.id: q for q in repo.assign_questions(sub.assignment_id)}
    a = repo.assign(sub.assignment_id)
    cfg = repo.settings(a.chat_id, now)
    text = AR.private_result_text(topic=a.plan.get("topic", ""), total=len(qs), me=ctx["me"], questions=qs, answers=ctx["answers"], threshold=int(cfg["mastery_threshold"]))
    parts = R.split_message(text)
    try:
        for n, part in enumerate(parts):
            await gw.send_text(sub.learner_id, part)
            if n < len(parts) - 1:
                await sleep(RESULT_PAUSE_SECONDS)
    except Exception as exc:  # noqa: BLE001
        kind = classify(exc)
        if kind == "rejected":                                                    # blocked the bot, or never started it: a normal state, not a fault
            repo.mark_result(sub.id, "unreachable", now, f"{type(exc).__name__}")
            repo.log(a.chat_id, "assign.result_unreachable", {"assignment": a.id})
            return
        if kind == "ambiguous":
            repo.mark_result(sub.id, "unconfirmed", now, f"{type(exc).__name__} while sending")
            repo.alert("warning", "assignment_result_unconfirmed", a.chat_id, "A private result may not have reached a learner (a timeout while sending). It was not sent again.")
            return
        repo.mark_result(sub.id, "", now, f"{type(exc).__name__}: {exc}")        # rate limited: back to waiting, and the job retries
        raise
    repo.mark_result(sub.id, "sent", now)


# ------------------------------------------------------------------ handlers for the job runner
def make_handlers(repo_cm: Callable[[], Any], gw: Any, now_fn: Callable[[], datetime],
                  sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> dict[str, Callable[[Job], Awaitable[None]]]:
    def guarded(fn, label: str, kind: str):
        async def handler(job: Job) -> None:
            with repo_cm() as repo:
                try:
                    if fn is run_result:
                        await fn(repo, gw, job, now_fn(), sleep)
                    else:
                        await fn(repo, gw, job, now_fn())
                except Exception as exc:  # noqa: BLE001
                    if job.attempts > MAX_RETRIES:
                        repo.alert("warning" if kind == KIND_RESULT else "critical", f"assign_{label}_failed", job.chat_id,
                                   f"The take-away step '{label}' failed {job.attempts} times: {type(exc).__name__}: {str(exc)[:200]}")
                    raise
        return handler

    return {KIND_CREATE: guarded(run_create, "create", KIND_CREATE), KIND_RESULT: guarded(run_result, "result", KIND_RESULT),
            KIND_REVIEW: guarded(run_review_job, "review", KIND_REVIEW)}


def register() -> None:
    """Plug into Phase 4's two hooks. Called by the worker (app/cm/tasks.py); never at import, so a test of the daily class stays a test of the daily class."""
    class_flow.HOOKS.review = review_hook
    class_flow.HOOKS.after_class = after_class_hook


def unregister() -> None:
    class_flow.HOOKS.review = None
    class_flow.HOOKS.after_class = None
