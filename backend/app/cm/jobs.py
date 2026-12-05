"""Job engine. Pure: it talks to a JobStore (SQL in store.py, in-memory in tests) and to an AlertSink.

Every job has an idempotency key (chat:date:step), so enqueueing twice, or retrying, can never create a second run.
Failure path: attempt 1 fails -> retry; retries 1, 2 and 3 fail -> dead (cm_dead_jobs row + alert).
A step that finished stays 'done' forever, so after a restart only unfinished steps run: no step repeats.
"""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Protocol

from app.cm.constants import JOB_LEASE_SECONDS, MAX_DEFERRALS, MAX_RETRIES, RETRY_BACKOFF_SECONDS
from app.cm.send_errors import retry_after_of

_KEY = re.compile(r"^-?[A-Za-z0-9_.-]+:\d{4}-\d{2}-\d{2}:[A-Za-z0-9_.-]+$")


def make_key(chat: int | str, day: date, step: str) -> str:
    key = f"{chat}:{day.isoformat()}:{step}"
    if not _KEY.match(key):
        raise ValueError(f"bad idempotency key {key!r}")
    return key


@dataclass
class Job:
    id: int
    idempotency_key: str
    kind: str
    payload: dict = field(default_factory=dict)
    chat_id: int | None = None
    run_at: datetime | None = None
    status: str = "pending"
    attempts: int = 0
    last_error: str = ""
    locked_at: datetime | None = None
    deferrals: int = 0                 # Phase 9: times the send pacer held this job back (not failures)


class JobStore(Protocol):
    def enqueue(self, key: str, kind: str, payload: dict, chat_id: int | None, run_at: datetime) -> tuple[Job, bool]: ...
    def claim_due(self, now: datetime, limit: int) -> list[Job]: ...      # marks running, attempts += 1
    def save(self, job: Job) -> None: ...
    def stuck(self, now: datetime, lease: timedelta) -> list[Job]: ...
    def add_dead(self, job: Job, reason: str, now: datetime) -> None: ...


class AlertSink(Protocol):
    def __call__(self, severity: str, type_: str, chat_id: int | None, message: str) -> None: ...


Handler = Callable[[Job], Awaitable[None]]
Gate = Callable[[Job], "str | None"]          # the reason a job must not run, or None
_HANDLERS: dict[str, Handler] = {}


def register_handler(kind: str):
    def deco(fn: Handler) -> Handler:
        _HANDLERS[kind] = fn
        return fn
    return deco


def get_handler(kind: str) -> Handler | None:
    return _HANDLERS.get(kind)


def backoff(attempt: int) -> timedelta:
    return timedelta(seconds=RETRY_BACKOFF_SECONDS[min(max(attempt, 1), len(RETRY_BACKOFF_SECONDS)) - 1])


def after_failure(job: Job, error: str, now: datetime) -> Job:
    """The state a job moves to when an attempt fails. attempts already counts this attempt."""
    error = error[:500]
    if job.attempts > MAX_RETRIES:
        return replace(job, status="dead", last_error=error, locked_at=None)
    return replace(job, status="retry", last_error=error, locked_at=None, run_at=now + backoff(job.attempts))


async def run_due(store: JobStore, alert: AlertSink, now: datetime, limit: int = 20,
                  handlers: dict[str, Handler] | None = None, gate: Gate | None = None) -> dict[str, int]:
    """`gate` (Phase 2) is asked before every handler. A job it refuses is CANCELLED with the reason, not failed: nothing
    was wrong with the job, the chat it belongs to is switched off, removed or disconnected, so no retry and no alert
    per job (the chat's own alert says why)."""
    handlers = handlers if handlers is not None else _HANDLERS
    counts = {"done": 0, "retry": 0, "dead": 0}
    for job in store.claim_due(now, limit):
        reason = gate(job) if gate is not None else None
        if reason:
            store.save(replace(job, status="cancelled", last_error=f"Not run: {reason}.", locked_at=None))
            counts["cancelled"] = counts.get("cancelled", 0) + 1
            continue
        handler = handlers.get(job.kind)
        try:
            if handler is None:
                raise LookupError(f"no handler for job kind {job.kind!r}")
            await handler(job)
        except Exception as exc:  # noqa: BLE001  the job boundary: any failure is recorded, never raised
            wait = retry_after_of(exc)
            if wait is not None and job.deferrals < MAX_DEFERRALS:
                # Phase 9: Telegram (or our own pacer) said "slow down". Nothing was sent, nothing is wrong: the job goes back in the queue for
                # that long and the attempt does not count, so a busy minute can never kill a job. MAX_DEFERRALS stops a loop that never ends.
                store.save(replace(job, status="retry", attempts=max(0, job.attempts - 1), deferrals=job.deferrals + 1, locked_at=None,
                                   run_at=now + timedelta(seconds=wait + 1), last_error=f"Held back by the send rate limit: {exc}"[:500]))
                counts["deferred"] = counts.get("deferred", 0) + 1
                continue
            new = after_failure(job, f"{type(exc).__name__}: {exc}", now)
            store.save(new)
            counts[new.status] += 1
            if new.status == "dead":
                store.add_dead(new, new.last_error, now)
                alert("critical" if _is_critical(new.kind) else "warning", "job_dead", new.chat_id,
                      f"Job {new.idempotency_key} failed {new.attempts} times and was moved to the dead-job list: {new.last_error}")
        else:
            store.save(replace(job, status="done", last_error="", locked_at=None))
            counts["done"] += 1
    return counts


def _is_critical(kind: str) -> bool:
    return kind.startswith(("class.", "exam.", "mock.", "lock.", "unlock.", "session.", "assign.", "sound."))     # session. (Phase 3): a dead step stalls a live lesson


def recover_stuck(store: JobStore, alert: AlertSink, now: datetime, lease_seconds: int = JOB_LEASE_SECONDS) -> int:
    """Startup (and periodic) recovery. A job left 'running' by a dead process counts as one failed attempt, so a
    job that crashes the process every time still ends up dead instead of looping. Finished steps are untouched."""
    n = 0
    for job in store.stuck(now, timedelta(seconds=lease_seconds)):
        new = after_failure(job, "interrupted: the process stopped while this step was running", now)
        if new.status == "retry":
            new = replace(new, run_at=job.run_at)           # resume at once and in its ORIGINAL place in the queue, so a
                                                            # session's later steps cannot overtake the interrupted one
        store.save(new)
        if new.status == "dead":
            store.add_dead(new, new.last_error, now)
            alert("warning", "job_dead", new.chat_id, f"Job {new.idempotency_key} was interrupted too many times: {new.last_error}")
        n += 1
    return n
