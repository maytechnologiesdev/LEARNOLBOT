"""Phase 8 flow: retention and deletion on request.

    every day at 02:30 UTC   retention.run     for each group: summarise every complete week and month that is about to lose its learner rows (the analytics keep it, with no
                                               learner in it), then remove learner records older than the retention period (12 months, adjustable per group), then mark the
                                               analytics of those periods as 'source purged'. Every run is a row (what was removed, how many) and an audit entry.
    a learner sends /deletemydata, or an Owner enters a request   -> a deletion request row (the deletion log) and a keyed job
    retention.delete         removes the learner's records in one transaction and marks the request done; the learner is told once

Like the other flows this holds DECISIONS and ORDER only; it talks to a repository (SQL in report_store.py, memory in the tests) and a gateway.

What is never removed: the analytics (counts only), the audit log (append-only by design), and the deletion log itself (it is what lets a restored backup be cleaned again).
Aggregates already stored on a class question, an assignment or a test (how many answered, how many were right) stay; they say nothing about who answered.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.cm import report_flow
from app.cm import report_rules as RR
from app.cm.channel_flow import classify
from app.cm.channel_rules import local_today
from app.cm.constants import MAX_RETRIES
from app.cm.jobs import Job, make_key
from app.cm.settings_layers import valid_timezone

KIND_RETENTION, KIND_DELETE = "retention.run", "retention.delete"
RETENTION_AT = (2, 30)                       # UTC: the quietest hour of a Lagos night, well before the 05:00 review


@dataclass(frozen=True)
class DeletionInfo:
    id: int
    learner_id: int
    chat_id: int | None                      # None = every group
    source: str                              # learner | admin
    requested_by: str
    status: str                              # pending | done | failed
    requested_at: datetime
    completed_at: datetime | None = None
    counts: dict = field(default_factory=dict)
    notice_status: str = ""                  # '' | sending | sent | unreachable | unconfirmed


# ------------------------------------------------------------------ the planner
def plan(repo: Any, now: datetime) -> dict[str, int]:
    """Queue today's retention run (once; the key is the date). Disabled = nothing is queued. It runs at 02:30 UTC, or at once if that time has passed."""
    cfg = repo.settings(None, now)
    if not cfg.get("retention.enabled", True):
        return {"queued": 0}
    day = now.astimezone(timezone.utc).date()
    run_at = datetime(day.year, day.month, day.day, RETENTION_AT[0], RETENTION_AT[1], tzinfo=timezone.utc)
    return {"queued": 1 if repo.enqueue(make_key("global", day, "retention"), KIND_RETENTION, {"actor": "bot"}, None, run_at) else 0}


def run_now_job(repo: Any, now: datetime, actor: str) -> str:
    key = make_key("global", now.astimezone(timezone.utc).date(), f"retention.m{int(now.timestamp())}")
    repo.enqueue(key, KIND_RETENTION, {"actor": actor, "manual": True}, None, now)
    return key


# ------------------------------------------------------------------ retention
async def run_retention(repo: Any, now: datetime, actor: str = "bot", manual: bool = False) -> dict:
    """One pass over every group. Each group is its own unit: a failure in one is recorded and the others still run. The run is repeatable: removing what is already gone removes nothing."""
    gcfg = repo.settings(None, now)
    if not manual and not gcfg.get("retention.enabled", True):
        repo.log(None, "retention.skipped_disabled", {})
        return {"skipped": True}
    run_id = repo.start_retention("manual" if manual else "scheduled", actor, now)
    totals: dict[str, int] = {}
    chats: list[dict] = []
    errors: list[str] = []
    for chat_id, tz in repo.retention_chats():
        try:
            cfg = repo.settings(chat_id, now)
            months = int(cfg["retention_months"])
            zone = tz if valid_timezone(tz) else "UTC"
            today = local_today(now, zone)
            cutoff = RR.retention_cutoff(today, months)
            first = repo.oldest_day(chat_id, zone)
            secured = 0
            for p in RR.snapshot_periods(first, cutoff, today):                       # chronological within each kind, so each period's trend sees the one before it
                if repo.analytics(chat_id, p.kind, p.key) is None:
                    _reports, _entries, analytics = report_flow.compute(repo, chat_id, p, zone, cfg)
                    repo.save_analytics(chat_id, p, analytics, now)
                    secured += 1
            counts = repo.purge(chat_id, cutoff, zone, now)
            repo.mark_source_purged(chat_id, cutoff, now)
            for k, v in counts.items():
                totals[k] = totals.get(k, 0) + int(v)
            chats.append({"chat_id": chat_id, "months": months, "cutoff": cutoff.isoformat(), "periods_summarised": secured, "removed": RR.total(counts)})
        except Exception as exc:  # noqa: BLE001  one group's failure must not stop the others
            errors.append(f"chat {chat_id}: {type(exc).__name__}: {str(exc)[:200]}")
    try:
        gmonths = int(gcfg["retention_months"])
        for k, v in repo.purge_global(RR.retention_cutoff(now.astimezone(timezone.utc).date(), gmonths), now).items():
            totals[k] = totals.get(k, 0) + int(v)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"global: {type(exc).__name__}: {str(exc)[:200]}")
    detail = {"totals": totals, "chats": chats, "errors": errors}
    repo.finish_retention(run_id, "failed" if errors else "done", detail, "; ".join(errors)[:1000], now)
    repo.audit(actor, "cm.retention.run", f"retention:{run_id}", None, {"removed": RR.total(totals), "totals": totals, "errors": len(errors), "manual": manual})
    repo.log(None, "retention.run", {"run": run_id, "removed": RR.total(totals), "errors": len(errors)})
    if errors:
        repo.alert("warning", "retention_failed", None, "Retention could not finish: " + "; ".join(errors)[:600] + " It is safe to run again from the Data page.")
        raise RuntimeError("retention finished with errors: " + "; ".join(errors)[:300])
    repo.resolve_alerts(["retention_failed", "retention_overdue"], None, "Resolved automatically: retention ran.")
    return detail


async def run_retention_job(repo: Any, gw: Any, job: Job, now: datetime) -> None:
    await run_retention(repo, now, job.payload.get("actor") or "bot", bool(job.payload.get("manual")))


# ------------------------------------------------------------------ deletion on request
async def request_deletion(repo: Any, learner_id: int, now: datetime, *, source: str, requested_by: str, chat_id: int | None = None) -> tuple[str, int]:
    """Record the request (the deletion log) and queue the job. A learner who asks twice gets the same request: 'pending'."""
    existing = repo.open_deletion(learner_id, chat_id)
    if existing is not None:
        return "pending", existing.id
    rid = repo.create_deletion(learner_id, chat_id, source, requested_by[:120], now)
    repo.enqueue(make_key("global", now.astimezone(timezone.utc).date(), f"del.{rid}"), KIND_DELETE, {"request_id": rid}, None, now)
    repo.audit(requested_by if source == "admin" else "learner", "cm.data.delete_requested", f"learner:{learner_id}", None, {"request": rid, "scope": chat_id if chat_id else "all", "source": source})
    repo.log(chat_id, "data.delete_requested", {"request": rid, "source": source})
    return "created", rid


async def run_delete(repo: Any, gw: Any, job: Job, now: datetime) -> None:
    """Remove the learner's records in one transaction (it also marks the request done), then tell the learner once. Safe to run again: a finished request is left alone."""
    req = repo.deletion(int(job.payload["request_id"]))
    if req is None or req.status == "done":
        return
    counts = repo.erase_learner(req.id, now)
    repo.audit("bot", "cm.data.deleted", f"learner:{req.learner_id}", {"status": "pending"}, {"request": req.id, "source": req.source, "scope": req.chat_id if req.chat_id else "all", "removed": RR.total(counts), "counts": counts})
    repo.log(req.chat_id, "data.deleted", {"request": req.id, "removed": RR.total(counts)})
    if req.source == "learner" and repo.claim_deletion_notice(req.id):
        try:
            await gw.send_text(req.learner_id, RR.DELETE_DONE)
        except Exception as exc:  # noqa: BLE001
            how = classify(exc)
            repo.mark_deletion_notice(req.id, "unreachable" if how == "rejected" else "unconfirmed" if how == "ambiguous" else "")
            if how == "retry_after":
                return                                                                  # certainly not sent: the claim is given back, and the request is already done
            return
        repo.mark_deletion_notice(req.id, "sent")


async def replay_deletions(repo: Any, now: datetime, actor: str) -> dict:
    """After a backup was restored: carry out every finished deletion again, but only on records that existed when the deletion was done (a learner who joined in again afterwards keeps the new record)."""
    done = repo.done_deletions()
    totals: dict[str, int] = {}
    for d in done:
        for k, v in repo.erase_data(d.learner_id, d.chat_id, d.completed_at).items():
            totals[k] = totals.get(k, 0) + int(v)
    repo.audit(actor, "cm.data.replay_deletions", "deletion-log", None, {"requests": len(done), "removed": RR.total(totals), "totals": totals})
    repo.log(None, "data.replayed", {"requests": len(done), "removed": RR.total(totals)})
    return {"requests": len(done), "totals": totals}


# ------------------------------------------------------------------ handlers for the job runner
def make_handlers(repo_cm: Callable[[], Any], gw: Any, now_fn: Callable[[], datetime]) -> dict[str, Callable[[Job], Awaitable[None]]]:
    def guarded(fn, label: str):
        async def handler(job: Job) -> None:
            with repo_cm() as repo:
                try:
                    await fn(repo, gw, job, now_fn())
                except Exception as exc:  # noqa: BLE001
                    if job.attempts > MAX_RETRIES:
                        repo.alert("warning", f"{label}_job_failed", None, f"The step '{label}' failed {job.attempts} times: {type(exc).__name__}: {str(exc)[:200]}")
                    raise
        return handler

    return {KIND_RETENTION: guarded(run_retention_job, "retention"), KIND_DELETE: guarded(run_delete, "deletion")}


def job_kinds() -> list[str]:
    return [KIND_RETENTION, KIND_DELETE]
