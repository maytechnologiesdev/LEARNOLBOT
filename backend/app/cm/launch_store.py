"""Phase 9, SQL side: what the Health Centre page shows, the launch checklist, the drill record, the pilot week, and the two recovery tools that were still missing
(re-run a dead job, the global pause). Every change checks the role and writes an audit entry, like every other store of the module."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update

from app.administration.audit import audit
from app.cm import constants as C
from app.cm import centre_rules as CR
from app.cm import health, launch_rules as L
from app.cm import health_rules as HR
from app.cm import roles, store
from app.cm import schedule_view as SV
from app.cm.health_store import SqlHealthRepo
from app.core.errors import ValidationFailure
from app.database.models import CmAlert, CmChat, CmDeadJob, CmGroupSettings, CmJob
from app.database.models.cm_class_models import CmLockState
from app.database.models.cm_channel_models import CmPreflightResult
from app.database.models.cm_launch_models import CmDrillRun, CmLaunchItem, CmPilot


# ------------------------------------------------------------------ the upcoming schedule
def chat_facts(session, counts: dict, now: datetime) -> list[SV.ChatFacts]:
    out = []
    pre_rows = session.scalars(select(CmPreflightResult).where(CmPreflightResult.for_date >= (now - timedelta(days=1)).date())).all()
    for chat in session.scalars(select(CmChat).where(CmChat.status.in_(("active", "removed")))):
        gs = session.get(CmGroupSettings, chat.chat_id)
        is_channel = chat.chat_id == C.CHANNEL_ID
        pre = {(r.activity, r.for_date): (r.status, CR.preflight_reason(r.checks)) for r in pre_rows if r.chat_id == chat.chat_id}
        ok = chat.status == "active" and (is_channel or gs is None or bool(gs.ready))
        reason = "the bot was removed from this chat" if chat.status == "removed" else ("the bot is missing a right in this group" if not ok else "")
        runway = ({k: int(counts[k]) for k in ("runway_word", "runway_idiom", "runway_sound") if k in counts} if is_channel
                  else ({"classes_runway": int(counts["classes_runway"])} if "classes_runway" in counts else {}))
        out.append(SV.ChatFacts(chat.chat_id, chat.title or str(chat.chat_id), "channel" if is_channel else "group", chat.timezone, store.effective(session, chat.chat_id, now),
                                ok=ok, ok_reason=reason, active=True if gs is None else bool(gs.active), pre=pre, runway=runway))
    return out


SWEEP_KEYS = ("webhook", "telegram", "ai", "pacing_degraded", "disk_free_pct", "memory_free_pct", "load_per_cpu")     # measured only inside the worker
SNAPSHOT_FRESH_MINUTES = 20


def health_page(session, now: datetime) -> dict[str, Any]:
    """Everything the Health Centre page shows: the seven-area summary, the live indicators, the groups locked now, the next 24 hours and 7 days."""
    repo = SqlHealthRepo(session)
    ind = repo.gather(now)
    snap, taken = repo.load_snapshot()
    fresh = taken is not None and (now - taken) <= timedelta(minutes=SNAPSHOT_FRESH_MINUTES)
    if fresh:
        ind.update({k: snap[k] for k in SWEEP_KEYS if k in snap})
    findings = HR.evaluate(ind)
    items = SV.build(chat_facts(session, ind, now), now)
    comps = health.components(ind)
    areas = CR.areas(comps, findings, SV.within(items, now, 24 * 7), repo.open_alert_rows())
    return {"next24": SV.within(items, now, 24), "week": items, "worst24": SV.worst(SV.within(items, now, 24)), "indicators": ind,
            "areas": areas, "headline": CR.headline(areas), "rows": CR.indicators(ind, findings), "locks": CR.lock_rows(repo.open_locks(), now),
            "snapshot_at": taken, "snapshot_fresh": fresh}


# ------------------------------------------------------------------ the launch checklist, drills, pilot
def _latest_drills(session) -> dict[str, str]:
    out: dict[str, str] = {}
    for r in session.scalars(select(CmDrillRun).order_by(CmDrillRun.ran_at, CmDrillRun.id)):
        out[r.drill] = r.result
    return out


def current_pilot(session) -> CmPilot | None:
    return session.scalar(select(CmPilot).order_by(CmPilot.id.desc()).limit(1))


def pilot_view(session, now: datetime) -> dict | None:
    p = current_pilot(session)
    if p is None or p.status == "abandoned":
        return None
    alerts = [{"severity": a.severity, "type": a.type, "created_at": a.created_at, "resolved_at": a.resolved_at} for a in session.scalars(select(CmAlert))]
    r = L.evaluate_pilot(p.started_at, now, alerts)
    return {"pilot": p, "result": r}


def launch_page(session, now: datetime) -> dict[str, Any]:
    ind = SqlHealthRepo(session).gather(now)
    ind["alerts_open_serious"] = session.scalar(select(func.count()).select_from(CmAlert).where(CmAlert.status != "resolved", CmAlert.severity.in_(("warning", "critical")))) or 0
    ind["locks_open"] = session.scalar(select(func.count()).select_from(CmLockState).where(CmLockState.unlocked_at.is_(None))) or 0
    drills, pv = _latest_drills(session), pilot_view(session, now)
    ev = L.evidence(ind, drills, pv["result"].status if pv else None)
    signed = {r.item_key: r for r in session.scalars(select(CmLaunchItem))}
    items = [{"item": i, "ok": ev[i.key][0] if i.auto else None, "why": ev[i.key][1] if i.auto else "", "row": signed.get(i.key)} for i in L.ITEMS]
    history = session.scalars(select(CmDrillRun).order_by(CmDrillRun.ran_at.desc()).limit(20)).all()
    return {"items": items, "ready": L.launch_ready({k for k, r in signed.items() if r.status == "signed"}), "drills": L.REQUIRED_DRILLS, "latest": drills,
            "history": history, "pilot": pv}


def sign_item(session, actor: str, role: str, key: str, note: str, now: datetime) -> None:
    roles.require(role, "launch.manage")
    page = launch_page(session, now)
    ev = {i["item"].key: (i["ok"], i["why"]) for i in page["items"] if i["item"].auto}
    ok, why = L.can_sign(key, {k: (bool(v[0]), v[1]) for k, v in ev.items()})
    if not ok:
        raise ValidationFailure(why)
    row = session.get(CmLaunchItem, key) or CmLaunchItem(item_key=key)
    row.status, row.note, row.signed_by, row.signed_at = "signed", note.strip()[:500], actor, now
    session.merge(row)
    audit(session, actor, "cm.launch.sign", key, None, {"note": row.note})


def unsign_item(session, actor: str, role: str, key: str) -> None:
    roles.require(role, "launch.manage")
    row = session.get(CmLaunchItem, key)
    if row is not None:
        row.status, row.signed_by, row.signed_at = "open", None, None
        audit(session, actor, "cm.launch.unsign", key, None, None)


def record_drill(session, actor: str, role: str, drill: str, result: str, note: str, now: datetime) -> None:
    roles.require(role, "launch.manage")
    if drill not in L.REQUIRED_DRILLS or result not in ("passed", "failed"):
        raise ValidationFailure("Choose one of the listed drills and a result.")
    session.add(CmDrillRun(drill=drill, result=result, note=note.strip()[:1000], ran_by=actor, ran_at=now))
    audit(session, actor, "cm.launch.drill", drill, None, {"result": result})


def start_pilot(session, actor: str, role: str, now: datetime) -> None:
    roles.require(role, "launch.manage")
    cur = current_pilot(session)
    if cur is not None and cur.status == "running":
        raise ValidationFailure("A pilot week is already running.")
    session.add(CmPilot(started_at=now, ends_at=now + timedelta(days=L.PILOT_DAYS), status="running", started_by=actor))
    audit(session, actor, "cm.launch.pilot_start", "pilot", None, {"ends": (now + timedelta(days=L.PILOT_DAYS)).isoformat()})


def stop_pilot(session, actor: str, role: str) -> None:
    roles.require(role, "launch.manage")
    cur = current_pilot(session)
    if cur is None or cur.status != "running":
        raise ValidationFailure("No pilot week is running.")
    cur.status = "abandoned"
    audit(session, actor, "cm.launch.pilot_stop", "pilot", None, None)


# ------------------------------------------------------------------ recovery tools
def dead_jobs(session, limit: int = 50):
    rows = session.execute(select(CmDeadJob, CmJob).join(CmJob, CmJob.job_id == CmDeadJob.job_id).where(CmJob.status == "dead", CmDeadJob.rerun_at.is_(None))
                           .order_by(CmDeadJob.failed_at.desc()).limit(limit)).all()
    return [{"dead": d, "job": j} for d, j in rows]


def live_sessions(session, now: datetime, limit: int = 20) -> list[dict]:
    """Sessions that are scheduled or running, with how long since each last moved: the ones the Restart session tool is for."""
    from app.cm import session_store as ss
    from app.database.models import CmSession

    rows = session.execute(select(CmSession, CmChat.title).join(CmChat, CmChat.chat_id == CmSession.chat_id)
                           .where(CmSession.status.in_(("scheduled", "running"))).order_by(CmSession.id.desc()).limit(limit)).all()
    return [{"s": r, "title": t or str(r.chat_id), "where": ss.where(r), "idle": max(0, int((now - (r.updated_at or r.created_at)).total_seconds() // 60))} for r, t in rows]


def restart_session(session, actor: str, role: str, session_id: int) -> None:
    from app.cm import session_store as ss

    ss.restart_session(session, actor, role, session_id)


def rerun_dead_job(session, actor: str, role: str, job_id: int, now: datetime) -> None:
    """Put a dead job back in the queue as new (no attempts, no deferrals). The job's own idempotency (a message is sent once, a lock is taken once) makes this safe."""
    roles.require(role, "recovery.run")
    job = session.get(CmJob, job_id, with_for_update=True)
    if job is None or job.status != "dead":
        raise ValidationFailure("That job is not dead, so there is nothing to re-run.")
    session.execute(update(CmJob).where(CmJob.job_id == job_id).values(status="pending", attempts=0, deferrals=0, run_at=now, locked_at=None, last_error=f"Re-run by {actor}."))
    session.execute(update(CmDeadJob).where(CmDeadJob.job_id == job_id, CmDeadJob.rerun_at.is_(None)).values(rerun_at=now))
    audit(session, actor, "cm.recovery.rerun_job", job.idempotency_key, {"status": "dead"}, {"status": "pending"})


def set_global_pause(session, actor: str, role: str, on: bool) -> None:
    """Stop (or restart) every automatic post, class, test and report at once. It is the global 'paused' setting, written by Owner or Moderator."""
    roles.require(role, "recovery.run")
    store.set_setting(session, actor, C.OWNER, "paused", bool(on), None)
    audit(session, actor, "cm.recovery.global_pause", "paused", None, {"on": bool(on)})
