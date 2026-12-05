"""Dashboard pages for teaching sessions (Phase 3): the Sessions list, a live session page, and the controls.

Same login, session, CSRF and roles as cm_router.py. Every change goes through app/cm/session_store.py (role check + audit entry).
Pause, resume, cancel, start and the per-session threshold and loop settings need the 'group.control' right (Owner, Moderator).
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.admin_web.cm_router import _need, _role
from app.admin_web.router import Auth, _guard, _redirect, csrf_protect, current, flash, render, templates
from app.cm import roles
from app.cm import session_rules as R
from app.cm import session_store as ss
from app.core.errors import ValidationFailure
from app.database.session import sync_session

router = APIRouter(prefix="/admin/cm/sessions", include_in_schema=False)
BASE = "/admin/cm/sessions"

templates.env.filters["cm_when"] = lambda d: d.strftime("%d %b %Y %H:%M UTC") if d else "never"
templates.env.filters["cm_pct"] = lambda n, d: "no answers" if not d else f"{round(n * 100 / d)}% ({n} of {d})"


@router.get("/", response_class=HTMLResponse)
def sessions_page(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        rows = ss.list_sessions(s)
        groups = ss.eligible_groups(s)
        flagged = ss.flagged_concepts(s)
        s.expunge_all()
    return render(request, "cm_sessions.html", auth, role=role, rows=rows, groups=groups, flagged=flagged, can_control=roles.can(role, "group.control"),
                  sample=json.dumps(R.SAMPLE_PLAN, indent=2), types=R.QUESTION_TYPES)


@router.get("/{session_id}", response_class=HTMLResponse)
def session_page(session_id: int, request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        d = ss.get_session(s, session_id)
        if d is None:
            raise HTTPException(status_code=404, detail="not found")
        s.expunge_all()
    return render(request, "cm_session.html", auth, role=role, d=d, can_control=roles.can(role, "group.control"))


@router.post("/create")
def create(chat_id: int = Form(...), kind: str = Form("class"), title: str = Form(""), time_limit: str = Form(""), plan: str = Form(""), auth: Auth = Depends(csrf_protect)):
    try:
        raw = json.loads(plan)
    except ValueError:
        return flash(_redirect(BASE + "/"), "The plan must be valid JSON.", "error")
    try:
        with sync_session() as s:
            new_id, warnings = ss.create_session(s, auth.actor.id, _role(s, auth) or "", chat_id, raw, kind, title, time_limit)
    except ValidationFailure as exc:
        return flash(_redirect(BASE + "/"), exc.user_message, "error")
    note = "The session is queued. It starts within a minute."
    return flash(_redirect(f"{BASE}/{new_id}"), note + (" Note: " + " ".join(warnings)[:180] if warnings else ""), "ok")


def _run(session_id: int, auth: Auth, op, message: str):
    def action():
        with sync_session() as s:
            op(s, auth.actor.id, _role(s, auth) or "")
    return _guard(action, f"{BASE}/{session_id}", message)


@router.post("/{session_id}/pause")
def pause(session_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(session_id, auth, lambda s, a, r: ss.pause_session(s, a, r, session_id), "Paused. Nothing will run until you resume it.")


@router.post("/{session_id}/resume")
def resume(session_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(session_id, auth, lambda s, a, r: ss.resume_session(s, a, r, session_id), "Resumed. It carries on where it stopped, within a minute.")


@router.post("/{session_id}/cancel")
def cancel(session_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(session_id, auth, lambda s, a, r: ss.cancel_session(s, a, r, session_id), "Cancelled. The group is told nothing more.")


@router.post("/{session_id}/setting")
def setting(session_id: int, key: str = Form(""), value: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(session_id, auth, lambda s, a, r: ss.set_session_setting(s, a, r, session_id, key, value), "Saved for this session. It applies from the next decision.")
