"""Phase 3 flow: one teaching session in a group, from the opening message to the summary.

Like channel_flow.py and group_flow.py this holds DECISIONS and ORDER only. It talks to a `SessionRepo` (SQL in session_store.py,
memory in the tests) and a gateway (aiogram in cm/gateway.py, a fake in the tests); it never imports SQLAlchemy or aiogram.

A session is a plan (sections of concepts, each with its questions) and a CURSOR saying where it is:

    start -> section -> teach -> ask -> (the poll is open: the session WAITS) -> wait -> result -+-> teach   (next concept)
                          ^                                                                      +-> section_end -> section / end
                          +---------------- reteach <-------------------------- below threshold --+

Everything between two waits runs inside ONE job (`session.step`), and the cursor is saved after every phase, so a restart in
the middle of a lesson carries on at the exact phase and question. The only waits are the open polls: `ask` queues the next
job for the end of the question's window, in the same transaction that bumps the step number. A job that runs for a step that
is no longer current does nothing, so a retry, a duplicate or a resume can never run a step twice.

Every message the session sends has its own row and its own key, and goes pending -> sending -> sent, exactly as in Phase 1.
A message is never sent twice. If the bot loses track of one (a crash after the send began) it is marked 'unconfirmed', NOT
sent again, and the continuation goes out. A poll that is unconfirmed cannot be tied to its answers, so that question is
voided (not counted) and the session moves on. Only a message Telegram certainly did not take is tried again.

Pause: nothing runs until an admin resumes. A question that is open when the session is paused is closed and evaluated when it
is resumed; answers that arrive after the window are not counted (Telegram stops taking them anyway).
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Protocol

from app.cm import class_rules, classroom_lock, group_rules
from app.cm import session_rules as R
from app.cm.channel_flow import PIECE_PAUSE_SECONDS, classify
from app.cm.jobs import Job, make_key

KIND_STEP = "session.step"


class SessionBlocked(Exception):
    """The session cannot go on right now (Telegram keeps timing out, or cannot be asked). Raised inside a job, so it is retried."""


@dataclass(frozen=True)
class SessionInfo:
    id: int
    chat_id: int
    kind: str
    day: date
    status: str
    title: str
    plan: dict
    cursor: dict
    step_no: int
    resumes: int
    settings: dict
    started_at: datetime | None
    is_test: bool = False
    pause_reason: str = ""
    created_by: str = ""


@dataclass(frozen=True)
class QuestionInfo:
    id: int
    session_id: int
    sec: int
    con: int
    attempt: int
    concept: str
    type: str
    text: str
    options: tuple[str, ...]
    correct: str
    explanation: str
    status: str                       # new | open | closed | void
    poll_id: str | None = None
    message_id: int | None = None
    sent_at: datetime | None = None
    responders: int = 0
    correct_count: int = 0
    skipped: int = 0


@dataclass(frozen=True)
class PieceInfo:
    id: int
    key: str
    kind: str                         # text | poll
    text: str
    payload: dict
    status: str                       # pending | sending | sent | unconfirmed


class SessionRepo(Protocol):
    def session(self, session_id: int) -> SessionInfo | None: ...
    def live_sessions(self) -> list[SessionInfo]: ...                         # status scheduled or running
    def step_job(self, chat_id: int, day: date, name: str) -> tuple[str, str] | None: ...     # (status, last_error) of a keyed job
    def enqueue(self, key: str, job_kind: str, payload: dict, chat_id: int, run_at: datetime) -> bool: ...
    def save_cursor(self, session_id: int, expect_step: int, cursor: dict) -> bool: ...
    def advance_to_wait(self, session_id: int, expect_step: int, cursor: dict, run_at: datetime) -> bool: ...
    def restart_step(self, session_id: int) -> int: ...                       # resumes += 1, returns the new value
    def set_status(self, session_id: int, status: str, now: datetime, reason: str = "") -> bool: ...
    def mark_started(self, session_id: int, now: datetime) -> bool: ...
    def open_section(self, session_id: int, position: int, title: str, now: datetime) -> None: ...
    def add_section_loop(self, session_id: int, position: int) -> None: ...
    def close_section(self, session_id: int, position: int, mastery: float | None, now: datetime) -> None: ...
    def section_results(self, session_id: int, position: int, min_responders: int) -> list[R.ConceptResult]: ...
    def get_or_create_question(self, session_id: int, sec: int, con: int, attempt: int, concept: str, spec: dict, now: datetime) -> QuestionInfo: ...
    def question(self, question_id: int) -> QuestionInfo | None: ...
    def mark_poll_sent(self, piece_id: int, question_id: int, message_id: int, poll_id: str, now: datetime) -> None: ...
    def close_question(self, question_id: int, now: datetime, void: bool) -> QuestionInfo: ...
    def piece(self, session_id: int, key: str, kind: str, text: str, payload: dict) -> PieceInfo: ...
    def claim_piece(self, piece_id: int) -> bool: ...
    def mark_piece(self, piece_id: int, status: str, *, message_id: int | None = None, error: str = "") -> None: ...
    def flag_concept(self, chat_id: int, concept: str, reason: str, session_id: int, now: datetime) -> None: ...
    def unflag_concept(self, chat_id: int, concept: str, now: datetime) -> None: ...
    def summary_inputs(self, session_id: int) -> dict: ...
    # Phase 4: the classroom lock (app/cm/classroom_lock.py LockRepo)
    def open_backup(self, chat_id: int): ...
    def begin_lock(self, chat_id: int, session_id: int | None, permissions: dict, now: datetime, reuse_backup_id: int | None) -> int: ...
    def confirm_lock(self, chat_id: int, now: datetime) -> None: ...
    def end_lock(self, chat_id: int, backup_id: int | None, now: datetime, reason: str) -> None: ...
    def lock_held(self, chat_id: int, session_id: int) -> bool: ...
    def log(self, chat_id: int | None, event: str, detail: dict | None = None) -> None: ...
    def audit(self, actor: str, action: str, target: str, before: dict | None, after: dict | None) -> None: ...
    def alert(self, severity: str, type_: str, chat_id: int | None, message: str) -> None: ...
    def resolve_alerts(self, types: list[str], chat_id: int | None, note: str) -> None: ...


class Gateway(Protocol):
    async def send_text(self, chat_id: int, text: str) -> int: ...
    async def send_audio(self, chat_id: int, audio: str, caption: str | None) -> tuple[int, str | None]: ...      # Phase 6: the audio of a sound lesson
    async def send_button_message(self, chat_id: int, text: str, label: str, url: str) -> int: ...          # Phase 5: a message with one link button
    async def send_group_poll(self, chat_id: int, question: str, options: list[str], correct_option_id: int,
                              explanation: str, open_period: int) -> tuple[int, str]: ...    # (message id, poll id)
    async def stop_poll(self, chat_id: int, message_id: int) -> None: ...
    async def group_rights(self, chat_id: int) -> group_rules.GroupRights: ...
    async def chat_permissions(self, chat_id: int) -> dict: ...                            # Phase 4: the classroom lock
    async def set_chat_permissions(self, chat_id: int, permissions: dict) -> None: ...


@dataclass
class _Ctx:
    now_fn: Callable[[], datetime] = field(default=lambda: datetime.now())
    doubts: int = 0                   # messages in doubt during this run; two in a row means Telegram is timing out
    locked: bool = False              # the classroom lock was checked during this run


# ------------------------------------------------------------------ jobs
def step_key(s: SessionInfo) -> str:
    return make_key(s.chat_id, s.day, R.step_key_name(s.id, s.step_no, s.resumes))


def enqueue_start(repo: SessionRepo, session_id: int, chat_id: int, day: date, run_at: datetime) -> bool:
    return repo.enqueue(make_key(chat_id, day, R.step_key_name(session_id, 0)), KIND_STEP, {"session_id": session_id, "step": 0}, chat_id, run_at)


def enqueue_resume(repo: SessionRepo, s: SessionInfo, run_at: datetime) -> bool:
    """Queue the current step again under a NEW key (the old one is 'done' or 'cancelled'). resumes was just bumped."""
    return repo.enqueue(step_key(s), KIND_STEP, {"session_id": s.id, "step": s.step_no}, s.chat_id, run_at)


def time_left(s: SessionInfo, now: datetime) -> bool:
    limit = int(s.settings["time_limit_minutes"])
    return s.started_at is None or now < s.started_at + timedelta(minutes=limit)


# ------------------------------------------------------------------ sending, one tracked message at a time
async def _say(repo: SessionRepo, gw: Gateway, s: SessionInfo, name: str, text: str, ctx: _Ctx, sleep, button: dict | None = None) -> None:
    parts = R.split_message(text)
    for n, part in enumerate(parts, 1):
        with_button = button if (button and n == len(parts)) else None                    # a link button goes on the last piece only
        pc = repo.piece(s.id, R.message_key(s.id, name, n), "text", part, {"button": with_button} if with_button else {})
        if pc.status in ("sent", "unconfirmed"):
            continue
        if pc.status == "sending":
            _in_doubt(repo, s, pc, "the bot lost track of it after the send began", ctx)
            continue
        if not repo.claim_piece(pc.id):
            continue
        try:
            btn = (pc.payload or {}).get("button")
            mid = await (gw.send_button_message(s.chat_id, pc.text, btn["text"], btn["url"]) if btn else gw.send_text(s.chat_id, pc.text))
        except Exception as exc:  # noqa: BLE001
            if classify(exc) != "ambiguous":                   # certainly not sent: safe to try again later
                repo.mark_piece(pc.id, "pending", error=f"{type(exc).__name__}: {exc}"[:300])
                raise
            _in_doubt(repo, s, pc, f"{type(exc).__name__} while sending", ctx)
            continue
        repo.mark_piece(pc.id, "sent", message_id=mid)
        await sleep(PIECE_PAUSE_SECONDS)


async def say(repo: SessionRepo, gw: Gateway, s: SessionInfo, name: str, text: str, now_fn: Callable[[], datetime],
              sleep: Callable[[float], Awaitable[None]] | None = None, button: dict | None = None) -> None:
    """One tracked message outside a running session (the topic announcement, the reminder, Phase 5's take-away button and review): same
    outbox, same never-twice rule. `button` is {"text", "url"}: a link button under the last piece."""
    await _say(repo, gw, s, name, text, _Ctx(now_fn=now_fn), sleep or asyncio.sleep, button)


async def _say_audio(repo: SessionRepo, gw: Gateway, s: SessionInfo, name: str, item: dict, ctx: _Ctx, sleep) -> None:
    """Phase 6: one tracked audio message of a lesson (a sound, an example word). Same outbox and never-twice rule as text. Audio that
    Telegram refuses (a dead link, a wrong file ID) never stops the lesson: it goes on without it, with a warning alert."""
    from app.cm.session_rules import message_key

    pc = repo.piece(s.id, message_key(s.id, name), "audio", item.get("caption") or "", {"audio": item["audio"]})
    if pc.status in ("sent", "unconfirmed"):
        return
    if pc.status == "sending":
        _in_doubt(repo, s, pc, "the bot lost track of the audio after the send began", ctx)
        return
    if not repo.claim_piece(pc.id):
        return
    caption = f"<b>{R.esc(pc.text)}</b>" if pc.text else None
    try:
        mid, _file_id = await gw.send_audio(s.chat_id, pc.payload["audio"], caption)
    except Exception as exc:  # noqa: BLE001
        how = classify(exc)
        if how == "retry_after":                                    # rate limited: not sent, so the step is tried again
            repo.mark_piece(pc.id, "pending", error=f"{type(exc).__name__}: {exc}"[:300])
            raise
        if how == "rejected":                                       # refused for good: carry on without it, and say so
            repo.mark_piece(pc.id, "unconfirmed", error=f"audio refused: {type(exc).__name__}: {exc}"[:300])
            repo.alert("warning", "session_audio_failed", s.chat_id,
                       f"The audio of '{s.title}' could not be sent ({type(exc).__name__}); the lesson went on without it. Check the audio link or file ID.")
            repo.log(s.chat_id, "session.audio_failed", {"session": s.id, "key": pc.key, "error": type(exc).__name__})
            return
        _in_doubt(repo, s, pc, f"{type(exc).__name__} while sending audio", ctx)
        return
    repo.mark_piece(pc.id, "sent", message_id=mid)
    await sleep(PIECE_PAUSE_SECONDS)


def _in_doubt(repo: SessionRepo, s: SessionInfo, pc: PieceInfo, why: str, ctx: _Ctx) -> None:
    repo.mark_piece(pc.id, "unconfirmed", error=why[:300])
    repo.log(s.chat_id, "session.message_unconfirmed", {"session": s.id, "key": pc.key, "why": why})
    repo.alert("warning", "session_message_unconfirmed", s.chat_id,
               f"A message of the session '{s.title}' may not have reached the group ({why}). It was not sent again and the session "
               "carried on. Look at the group; if something is missing, say so there.")
    ctx.doubts += 1
    if ctx.doubts >= 2:
        raise SessionBlocked("Telegram keeps timing out")


# ------------------------------------------------------------------ the loop
async def drive(repo: SessionRepo, gw: Gateway, session_id: int, step: int, now_fn: Callable[[], datetime],
                sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> str:
    """Run the session from its cursor to its next wait (or its end). Returns 'wait' | 'stop' | 'stale'."""
    ctx = _Ctx(now_fn=now_fn)
    for _ in range(1000):                                     # a safety net: no plan can loop this long
        s = repo.session(session_id)
        if s is None or s.step_no != step or s.status not in ("scheduled", "running"):
            return "stale"
        if s.status == "scheduled" and s.cursor.get("phase") != "start":
            return "stale"
        now = now_fn()
        if s.status == "running" and s.settings.get("lock") and not ctx.locked:
            await _ensure_lock(repo, gw, s, now, ctx)               # a resumed class closes the group again
        out = await _PHASES[s.cursor["phase"]](repo, gw, s, now, ctx, sleep)
        if out != "go":
            return out
    raise RuntimeError("the session did not reach a wait or an end")


def _cur(s: SessionInfo):
    c = s.cursor
    sec, con, att = c.get("sec", 0), c.get("con", 0), c.get("att", 1)
    concept = s.plan["sections"][sec]["concepts"][con] if c.get("phase") not in ("start", "end") and sec < len(s.plan["sections"]) else None
    return sec, con, att, concept


def _go(repo: SessionRepo, s: SessionInfo, cursor: dict) -> str:
    if not repo.save_cursor(s.id, s.step_no, cursor):
        return "stale"
    return "go"


async def _ensure_lock(repo, gw, s, now, ctx) -> None:
    if not repo.lock_held(s.chat_id, s.id):
        await classroom_lock.lock(repo, gw, s.chat_id, s.id, now)
        repo.log(s.chat_id, "session.locked", {"session": s.id})
    ctx.locked = True


async def _release(repo, gw, s, now, ctx, sleep) -> None:
    """Open the group again once the session is over. A failure never fails the session: the reconciler retries every few minutes
    and raises a critical alert, so a locked group is always noticed."""
    if not s.settings.get("lock"):
        return
    try:
        result = await classroom_lock.unlock(repo, gw, s.chat_id, now, "the class ended")
    except Exception as exc:  # noqa: BLE001
        repo.alert("critical", "unlock_failed", s.chat_id, f"The group could not be unlocked after '{s.title}' ({type(exc).__name__}). "
                   "The bot keeps trying. If it stays locked, use Unlock now on the Classroom page.")
        repo.log(s.chat_id, "session.unlock_failed", {"session": s.id, "error": type(exc).__name__})
        return
    repo.resolve_alerts(["unlock_failed", "class_lock_stuck"], s.chat_id, "Resolved automatically: the group was unlocked.")
    repo.log(s.chat_id, "session.unlocked", {"session": s.id, "result": result})
    if result == "unlocked":
        await _say(repo, gw, s, "unlocked", class_rules.unlocked_text(), ctx, sleep)


async def _start(repo, gw, s, now, ctx, sleep) -> str:
    deadline = s.settings.get("start_deadline")                 # set for a daily class: a class that cannot start in time is missed, not started late
    if deadline and now > datetime.fromisoformat(deadline):
        repo.set_status(s.id, "cancelled", now, reason=f"{class_rules.MISSED_MARK}it could not start before {deadline[:16].replace('T', ' ')} UTC.")
        repo.alert("critical", "class_missed", s.chat_id, f"The class '{s.title}' did not start in time and was cancelled. Use Start class now on the Classroom page if it should still run.")
        repo.log(s.chat_id, "session.missed", {"session": s.id, "deadline": deadline})
        repo.audit("bot", "cm.session.missed", f"session:{s.id}", None, {"deadline": deadline})
        return "stop"
    want_lock = bool(s.settings.get("lock"))
    try:
        rights = await gw.group_rights(s.chat_id)             # the gate only knows the last hourly check; look now
    except Exception as exc:  # noqa: BLE001
        raise SessionBlocked(f"Telegram could not be asked about the group ({type(exc).__name__})") from exc
    verdict = group_rules.evaluate(rights, restriction_enabled=want_lock)
    if not verdict.ready:
        repo.set_status(s.id, "paused", now, reason=f"The session did not start: {verdict.detail}")
        repo.alert("critical", "session_start_blocked", s.chat_id, f"The session '{s.title}' did not start: {verdict.detail} Fix it, then resume the session.")
        repo.log(s.chat_id, "session.start_blocked", {"session": s.id, "state": verdict.state})
        return "stop"
    if want_lock:
        await _ensure_lock(repo, gw, s, now, ctx)              # before the class is marked running: a failed lock retries the start
    repo.mark_started(s.id, now)
    repo.resolve_alerts(["session_start_blocked"], s.chat_id, "Resolved automatically: the session started.")
    repo.log(s.chat_id, "session.started", {"session": s.id, "kind": s.kind, "test": s.is_test})
    repo.audit("bot", "cm.session.start", f"session:{s.id}", None, {"title": s.title, "kind": s.kind})
    await _say(repo, gw, s, "open", R.opening_text(s.plan), ctx, sleep)
    return _go(repo, s, {"phase": "section", "sec": 0, "con": 0, "att": 1})


async def _section(repo, gw, s, now, ctx, sleep) -> str:
    sec = s.cursor["sec"]
    repo.open_section(s.id, sec, s.plan["sections"][sec]["title"], now)
    await _say(repo, gw, s, f"s{sec}.intro", R.section_text(s.plan, sec), ctx, sleep)
    return _go(repo, s, {"phase": "teach", "sec": sec, "con": 0, "att": 1})


async def _teach(repo, gw, s, now, ctx, sleep) -> str:
    sec, con, _, concept = _cur(s)
    if not time_left(s, now):
        return await _unfinished(repo, gw, s, now, ctx, sleep)
    if not concept.get("quiz_only"):                           # the final assessment asks without teaching first
        await _say(repo, gw, s, f"s{sec}.c{con}.teach", R.teach_text(concept), ctx, sleep)
        for n, item in enumerate(concept.get("audio") or [], 1):  # Phase 6: a sound lesson plays its audio after the explanation
            await _say_audio(repo, gw, s, f"s{sec}.c{con}.audio{n}", item, ctx, sleep)
    return _go(repo, s, {"phase": "ask", "sec": sec, "con": con, "att": 1})


async def _reteach(repo, gw, s, now, ctx, sleep) -> str:
    sec, con, att, concept = _cur(s)
    if not time_left(s, now):
        return await _unfinished(repo, gw, s, now, ctx, sleep)
    await _say(repo, gw, s, f"s{sec}.c{con}.a{att}.reteach", R.reteach_text(concept, att - 1, int(s.settings["max_reteach_loops"])), ctx, sleep)
    return _go(repo, s, {"phase": "ask", "sec": sec, "con": con, "att": att})


async def _ask(repo, gw, s, now, ctx, sleep) -> str:
    sec, con, att, concept = _cur(s)
    spec = dict(concept["questions"][att - 1])
    spec["options"] = R.shuffle_options(spec["options"], spec["correct"], spec["type"], f"{s.id}:{sec}:{con}:{att}")
    q = repo.get_or_create_question(s.id, sec, con, att, concept["name"], spec, now)
    seconds = int(s.settings["question_seconds"])
    if q.status == "new":
        pc = repo.piece(s.id, R.message_key(s.id, f"s{sec}.c{con}.a{att}.q"), "poll", q.text,
                        {"question_id": q.id, "options": list(q.options), "correct_option_id": list(q.options).index(q.correct),
                         "explanation": q.explanation, "open_period": seconds})
        if pc.status == "sending":
            _in_doubt(repo, s, pc, "the bot lost track of the poll after the send began", ctx)
        elif pc.status == "pending":
            if repo.claim_piece(pc.id):
                try:
                    mid, poll_id = await gw.send_group_poll(s.chat_id, q.text, list(q.options), pc.payload["correct_option_id"], q.explanation, seconds)
                except Exception as exc:  # noqa: BLE001
                    if classify(exc) != "ambiguous":
                        repo.mark_piece(pc.id, "pending", error=f"{type(exc).__name__}: {exc}"[:300])
                        raise
                    _in_doubt(repo, s, pc, f"{type(exc).__name__} while sending the poll", ctx)
                else:
                    repo.mark_poll_sent(pc.id, q.id, mid, poll_id, ctx.now_fn())   # the time Telegram took it: response seconds count from here
        q = repo.question(q.id) or q
    if q.status == "new":                                     # the poll is in doubt: it cannot be tied to answers, so it is voided
        q = repo.close_question(q.id, now, void=True)
        repo.log(s.chat_id, "session.question_voided", {"session": s.id, "question": q.id, "concept": q.concept})
        return _go(repo, s, {"phase": "result", "sec": sec, "con": con, "att": att, "qid": q.id})
    run_at = (q.sent_at or now) + timedelta(seconds=seconds + R.CLOSE_GRACE_SECONDS)
    ok = repo.advance_to_wait(s.id, s.step_no, {"phase": "wait", "sec": sec, "con": con, "att": att, "qid": q.id}, run_at)
    return "wait" if ok else "stale"


async def _wait(repo, gw, s, now, ctx, sleep) -> str:
    sec, con, att, _ = _cur(s)
    q = repo.question(s.cursor["qid"])
    if q is not None and q.status == "open":
        due = (q.sent_at or now) + timedelta(seconds=int(s.settings["question_seconds"]) + R.CLOSE_GRACE_SECONDS)
        if now < due:
            # A resume, a retry or a duplicate job got here before the window ended. Never cut the learners' time short:
            # queue this step again for the moment the window closes.
            repo.restart_step(s.id)
            fresh = repo.session(s.id)
            if fresh is not None:
                enqueue_resume(repo, fresh, due)
            return "wait"
        try:
            if q.message_id is not None:
                await gw.stop_poll(s.chat_id, q.message_id)    # Telegram closes it by itself too; this makes sure
        except Exception as exc:  # noqa: BLE001  a poll that is already closed answers with an error: nothing to do
            repo.log(s.chat_id, "session.stop_poll_failed", {"session": s.id, "error": type(exc).__name__})
        q = repo.close_question(q.id, now, void=False)
        repo.log(s.chat_id, "session.question_closed", {"session": s.id, "question": q.id, "responders": q.responders, "correct": q.correct_count, "skipped": q.skipped})
    return _go(repo, s, {"phase": "result", "sec": sec, "con": con, "att": att, "qid": s.cursor["qid"]})


async def _result(repo, gw, s, now, ctx, sleep) -> str:
    sec, con, att, concept = _cur(s)
    q = repo.question(s.cursor["qid"])
    cfg = s.settings
    name = f"s{sec}.c{con}.a{att}.result"
    if q is None or q.status == "void":
        await _say(repo, gw, s, name, R.void_text(concept["name"]), ctx, sleep)
        return _after_concept(repo, s, sec, con)
    loops_used = att - 1
    d = R.decide(responders=q.responders, correct=q.correct_count, threshold=int(cfg["mastery_threshold"]), min_responders=int(cfg["min_responders"]),
                 loops_used=loops_used, max_loops=int(cfg["max_reteach_loops"]), has_next_question=att < len(concept["questions"]),
                 time_left=time_left(s, now))
    text = R.result_text(concept["name"], d, threshold=int(cfg["mastery_threshold"]), min_responders=int(cfg["min_responders"]),
                         correct_answer=q.correct, loops_left=int(cfg["max_reteach_loops"]) - loops_used - 1)
    await _say(repo, gw, s, name, text, ctx, sleep)
    repo.log(s.chat_id, "session.decision", {"session": s.id, "concept": concept["name"], "attempt": att, "action": d.action,
                                            "responders": d.responders, "correct": d.correct})
    if d.action == "reteach":
        repo.add_section_loop(s.id, sec)
        return _go(repo, s, {"phase": "reteach", "sec": sec, "con": con, "att": att + 1})
    if d.action == "unfinished":
        return await _unfinished(repo, gw, s, now, ctx, sleep, cursor={"phase": "reteach", "sec": sec, "con": con, "att": att + 1})
    if d.action == "flag":
        repo.flag_concept(s.chat_id, concept["name"], d.reason, s.id, now)
        repo.log(s.chat_id, "session.concept_flagged", {"session": s.id, "concept": concept["name"], "reason": d.reason})
        repo.audit("bot", "cm.concept.flag", f"concept:{R.norm_concept(concept['name'])}", None, {"session": s.id, "reason": d.reason})
        repo.alert("info", "concept_flagged", s.chat_id, f"'{concept['name']}' was flagged for revision in '{s.title}': {d.reason}.")
    elif d.action == "met":
        repo.unflag_concept(s.chat_id, concept["name"], now)
    return _after_concept(repo, s, sec, con)


def _after_concept(repo: SessionRepo, s: SessionInfo, sec: int, con: int) -> str:
    nxt = R.next_concept(s.plan, sec, con)
    return _go(repo, s, {"phase": "teach", "sec": nxt[0], "con": nxt[1], "att": 1} if nxt else {"phase": "section_end", "sec": sec, "con": con, "att": 1})


async def _section_end(repo, gw, s, now, ctx, sleep) -> str:
    sec = s.cursor["sec"]
    mastery = R.section_mastery(repo.section_results(s.id, sec, int(s.settings["min_responders"])))
    repo.close_section(s.id, sec, mastery, now)
    repo.log(s.chat_id, "session.section_done", {"session": s.id, "section": sec + 1, "mastery": mastery})
    if sec + 1 < len(s.plan["sections"]):
        return _go(repo, s, {"phase": "section", "sec": sec + 1, "con": 0, "att": 1})
    return _go(repo, s, {"phase": "end"})


async def _end(repo, gw, s, now, ctx, sleep) -> str:
    data = repo.summary_inputs(s.id)
    summary = R.summarise(data["questions"], data["participants"], data["flagged"], int(s.settings["mastery_threshold"]), int(s.settings["min_responders"]))
    await _say(repo, gw, s, "end.summary", R.summary_text(s.title, summary, int(s.settings["mastery_threshold"])), ctx, sleep)
    repo.set_status(s.id, "done", now)
    repo.log(s.chat_id, "session.done", {"session": s.id, **{k: summary[k] for k in ("answers", "correct", "participants")}})
    repo.audit("bot", "cm.session.done", f"session:{s.id}", None, {"answers": summary["answers"], "participants": summary["participants"]})
    repo.resolve_alerts(["session_paused", "session_message_unconfirmed"], s.chat_id, "Closed: the session finished.")
    await _release(repo, gw, s, now, ctx, sleep)
    return "stop"


async def _unfinished(repo: SessionRepo, gw: Gateway, s: SessionInfo, now: datetime, ctx: _Ctx, sleep, cursor: dict | None = None) -> str:
    """The time limit was reached. What is finished stays finished: the cursor says where it stopped, and remaining_plan() gives
    the rest to Phase 4's carry-over. The closing words are a tracked message like any other."""
    if cursor is not None:
        repo.save_cursor(s.id, s.step_no, cursor)
    repo.set_status(s.id, "unfinished", now)
    repo.log(s.chat_id, "session.unfinished", {"session": s.id, "cursor": cursor or s.cursor})
    repo.audit("bot", "cm.session.unfinished", f"session:{s.id}", None, {"cursor": cursor or s.cursor})
    repo.alert("info", "session_unfinished", s.chat_id, f"'{s.title}' reached its time limit before the plan was finished. What is done is saved and will not be repeated.")
    await _say(repo, gw, s, "unfinished", R.unfinished_text(s.title), ctx, sleep)
    await _release(repo, gw, s, now, ctx, sleep)
    return "stop"


_PHASES = {"start": _start, "section": _section, "teach": _teach, "reteach": _reteach, "ask": _ask, "wait": _wait, "result": _result,
           "section_end": _section_end, "end": _end}


# ------------------------------------------------------------------ the watchdog (every minute)
def watch(repo: SessionRepo, now: datetime) -> dict[str, int]:
    """A live session must always have a step job that is waiting or running. This finds the ones that do not:
        no job at all          -> queue it again (the job was lost)
        job cancelled or dead  -> the group's gate closed, or the step failed for good: pause (or, if it never started, cancel)
                                  the session with the reason, and raise an alert. An admin resumes it when the cause is fixed.
        job done, step unchanged -> something stopped it half-way: queue the step again under a new key
    This is also what 'resume running sessions on every start' means: after a restart the first run of the watchdog queues
    whatever is missing, and the cursor puts the session back at the exact phase."""
    out = {"requeued": 0, "paused": 0, "cancelled": 0}
    for s in repo.live_sessions():
        job = repo.step_job(s.chat_id, s.day, R.step_key_name(s.id, s.step_no, s.resumes))
        if job is None:
            repo.enqueue(step_key(s), KIND_STEP, {"session_id": s.id, "step": s.step_no}, s.chat_id, now)
            repo.log(s.chat_id, "session.requeued", {"session": s.id, "step": s.step_no})
            out["requeued"] += 1
        elif job[0] in ("cancelled", "dead"):
            why = (job[1] or f"the step job is {job[0]}")[:300]
            if s.status == "scheduled":
                repo.set_status(s.id, "cancelled", now, reason=why)
                repo.log(s.chat_id, "session.cancelled_by_system", {"session": s.id, "why": why})
                repo.alert("warning", "session_paused", s.chat_id, f"The session '{s.title}' never started and was cancelled: {why}")
                out["cancelled"] += 1
            else:
                repo.set_status(s.id, "paused", now, reason=why)
                repo.log(s.chat_id, "session.paused_by_system", {"session": s.id, "why": why})
                repo.alert("critical" if job[0] == "dead" else "warning", "session_paused", s.chat_id,
                           f"The session '{s.title}' was paused automatically: {why} Fix the cause, then resume it from the Sessions page.")
                out["paused"] += 1
        elif job[0] == "done":
            n = repo.restart_step(s.id)
            s2 = repo.session(s.id)
            if s2 is not None:
                enqueue_resume(repo, s2, now)
            repo.log(s.chat_id, "session.restarted_step", {"session": s.id, "resumes": n})
            out["requeued"] += 1
    return out


# ------------------------------------------------------------------ handlers for the job runner
def make_handlers(repo_cm: Callable[[], Any], gw: Gateway, now_fn: Callable[[], datetime]) -> dict[str, Callable[[Job], Awaitable[None]]]:
    async def step(job: Job) -> None:
        with repo_cm() as repo:
            await drive(repo, gw, int(job.payload["session_id"]), int(job.payload["step"]), now_fn)
    return {KIND_STEP: step}
