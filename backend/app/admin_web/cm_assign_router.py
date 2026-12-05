"""Dashboard pages for the take-away assignments (Phase 5): the Assignments page (per group: the size table, recent assignments with participation,
classes with no assignment) and one page per assignment (questions, who tapped, who submitted, the review).

Same login, session, CSRF and roles as cm_router.py. Every change goes through app/cm/assign_store.py (role check + audit entry). Editing or
regenerating an assignment and the size table need 'assignment.manage' (Owner, Editor); creating one now, posting the button again, running the
review now and cancelling need 'assignment.run' (Owner, Moderator). Learner names appear here for admins only, never in the group.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.admin_web.cm_router import _need, _role
from app.admin_web.router import Auth, _guard, _redirect, csrf_protect, current, flash, render, templates
from app.cm import assign_rules as AR
from app.cm import assign_store as st
from app.cm import roles
from app.core.errors import ValidationFailure
from app.database.session import sync_session

router = APIRouter(prefix="/admin/cm/assignments", include_in_schema=False)
BASE = "/admin/cm/assignments"

templates.env.filters.setdefault("cm_when", lambda d: d.strftime("%d %b %Y %H:%M UTC") if d else "never")
templates.env.filters.setdefault("cm_pct", lambda n, d: "no answers" if not d else f"{round(n * 100 / d)}% ({n} of {d})")


def _can(role) -> dict:
    return {"can_manage": roles.can(role, "assignment.manage"), "can_run": roles.can(role, "assignment.run")}


@router.get("/", response_class=HTMLResponse)
def assignments_page(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        groups = st.overview(s)
        s.expunge_all()
    return render(request, "cm_assignments.html", auth, role=role, groups=groups, table_sample=json.dumps(AR.DEFAULT_TABLE), **_can(role))


@router.get("/{assignment_id}", response_class=HTMLResponse)
def assignment_page(assignment_id: int, request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        d = st.detail(s, assignment_id)
        if d is None:
            raise HTTPException(status_code=404, detail="not found")
        s.expunge_all()
    return render(request, "cm_assignment.html", auth, role=role, d=d, **_can(role))


def _run(back: str, auth: Auth, op, message: str):
    def action():
        with sync_session() as s:
            op(s, auth.actor.id, _role(s, auth) or "")
    return _guard(action, back, message)


@router.post("/create-now")
def create_now(chat_id: int = Form(...), session_id: int = Form(...), auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: st.create_now(s, a, r, chat_id, session_id), "Queued. The assignment is made and its button posted within a minute.")


@router.post("/{assignment_id}/regenerate")
def regenerate(assignment_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/{assignment_id}", auth, lambda s, a, r: st.regenerate(s, a, r, assignment_id), "The questions were chosen again from the class's results.")


@router.post("/{assignment_id}/edit")
def edit(assignment_id: int, questions: str = Form(""), auth: Auth = Depends(csrf_protect)):
    back = f"{BASE}/{assignment_id}"
    try:
        raw = json.loads(questions)
    except ValueError:
        return flash(_redirect(back), "The questions must be valid JSON.", "error")
    return _run(back, auth, lambda s, a, r: st.edit_questions(s, a, r, assignment_id, raw), "Saved. These are the questions learners will receive.")


@router.post("/{assignment_id}/repost")
def repost(assignment_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/{assignment_id}", auth, lambda s, a, r: st.post_button_again(s, a, r, assignment_id), "Queued. The button is posted again within a minute.")


@router.post("/{assignment_id}/review")
def review(assignment_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/{assignment_id}", auth, lambda s, a, r: st.run_review_now(s, a, r, assignment_id), "Queued. The review runs within a minute: it closes the assignment, marks it and sends the results.")


@router.post("/{assignment_id}/cancel")
def cancel(assignment_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: st.cancel(s, a, r, assignment_id), "Cancelled. Its link no longer works.")


@router.post("/programme")
def programme(chat_id: int = Form(...), paused: str = Form("false"), auth: Auth = Depends(csrf_protect)):
    on = paused.lower() in ("1", "true", "on", "yes")
    return _run(BASE + "/", auth, lambda s, a, r: st.set_paused(s, a, r, chat_id, on),
                "Take-away assignments and the review are paused for this group." if on else "Take-away assignments and the review are on again.")


@router.post("/table")
def table(chat_id: int = Form(...), value: str = Form(""), auth: Auth = Depends(csrf_protect)):
    try:
        raw = json.loads(value)
    except ValueError:
        return flash(_redirect(BASE + "/"), "The size table must be valid JSON.", "error")
    return _run(BASE + "/", auth, lambda s, a, r: st.set_table(s, a, r, chat_id, raw), "Saved for this group. The next assignment follows it.")


__all__ = ["router", "ValidationFailure"]
