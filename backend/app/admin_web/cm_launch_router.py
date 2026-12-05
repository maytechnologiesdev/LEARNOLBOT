"""Dashboard pages for hardening and launch (Phase 9): the Health Centre (live indicators and the upcoming schedule), Recovery (re-run a dead job, the global pause) and Launch
(the checklist, the failure-drill record, the pilot week).

Same login, session, CSRF and roles as cm_router.py. Viewing needs 'launch.view' (Owner, Editor, Moderator); signing the checklist, recording a drill and the pilot need 'launch.manage'
(Owner); re-running a job and the global pause need 'recovery.run' (Owner, Moderator). Every change goes through app/cm/launch_store.py (role check + audit entry).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse

from app.admin_web.cm_router import _need, _role
from app.admin_web.router import Auth, _guard, csrf_protect, current, render, templates
from app.cm import centre_rules as CR
from app.cm import health_rules as HR
from app.cm import launch_store as ls
from app.cm import roles, store
from app.cm.health_store import SqlHealthRepo
from app.database.session import sync_session

router = APIRouter(prefix="/admin/cm/launch", include_in_schema=False)
BASE = "/admin/cm/launch"

templates.env.filters.setdefault("cm_when", lambda d: d.strftime("%d %b %Y %H:%M UTC") if d else "never")


def _run(back: str, auth: Auth, op, message: str):
    def action():
        with sync_session() as s:
            op(s, auth.actor.id, _role(s, auth) or "")
    return _guard(action, back, message)


@router.get("/health", response_class=HTMLResponse)
def health_centre(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "launch.view")
        d = ls.health_page(s, store.now_utc())
        s.expunge_all()
    return render(request, "cm_health.html", auth, role=role, d=d, catalogue=HR.CATALOGUE, can_unlock=roles.can(role, "recovery.run"))


@router.get("/recovery", response_class=HTMLResponse)
def recovery(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "launch.view")
        now = store.now_utc()
        dead = ls.dead_jobs(s)
        paused = bool(store.effective(s, None).get("paused"))
        locks = CR.lock_rows(SqlHealthRepo(s).open_locks(), now)
        live = ls.live_sessions(s, now)
        s.expunge_all()
    return render(request, "cm_recovery.html", auth, role=role, dead=dead, paused=paused, locks=locks, live=live, can_run=roles.can(role, "recovery.run"))


@router.post("/recovery/restart")
def restart(session_id: int = Form(...), auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/recovery", auth, lambda s, a, r: ls.restart_session(s, a, r, session_id),
                "The session was queued again from where it stopped. Nothing already sent is sent twice.")


@router.post("/recovery/rerun")
def rerun(job_id: int = Form(...), auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/recovery", auth, lambda s, a, r: ls.rerun_dead_job(s, a, r, job_id, store.now_utc()), "The job was put back in the queue.")


@router.post("/recovery/pause")
def pause(on: str = Form(...), auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/recovery", auth, lambda s, a, r: ls.set_global_pause(s, a, r, on == "1"),
                "Everything automatic is paused." if on == "1" else "Automatic posting, classes, tests and reports are running again.")


@router.get("/", response_class=HTMLResponse)
def launch(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "launch.view")
        d = ls.launch_page(s, store.now_utc())
        s.expunge_all()
    return render(request, "cm_launch.html", auth, role=role, d=d, can_manage=roles.can(role, "launch.manage"))


@router.post("/sign")
def sign(key: str = Form(...), note: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: ls.sign_item(s, a, r, key, note, store.now_utc()), "Signed.")


@router.post("/unsign")
def unsign(key: str = Form(...), auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: ls.unsign_item(s, a, r, key), "The sign-off was removed.")


@router.post("/drill")
def drill(drill: str = Form(...), result: str = Form(...), note: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: ls.record_drill(s, a, r, drill, result, note, store.now_utc()), "The drill was recorded.")


@router.post("/pilot/start")
def pilot_start(auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: ls.start_pilot(s, a, r, store.now_utc()), "The pilot week has started.")


@router.post("/pilot/stop")
def pilot_stop(auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: ls.stop_pilot(s, a, r), "The pilot week was stopped.")
