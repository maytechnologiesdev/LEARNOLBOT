"""Dashboard pages for the daily class (Phase 4): the Classroom page (today's class, the lock, the lesson queue, the anonymised mistakes)
and one page per lesson.

Same login, session, CSRF and roles as cm_router.py. Every change goes through app/cm/class_store.py (role check + audit entry).
Writing, approving and generating lessons needs 'content.manage' (Owner, Editor); choosing today's lesson 'class.replace_topic';
starting a class 'group.control'; Unlock now 'recovery.run' (Owner, Moderator).
"""
from __future__ import annotations

import json
from datetime import date

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.admin_web.cm_router import _need, _role
from app.admin_web.router import Auth, _guard, _redirect, csrf_protect, current, flash, render, templates
from app.cm import class_rules as K
from app.cm import class_store as cs
from app.cm import group_store, roles
from app.core.errors import ValidationFailure
from app.database.session import sync_session

router = APIRouter(prefix="/admin/cm/classroom", include_in_schema=False)
BASE = "/admin/cm/classroom"

templates.env.filters.setdefault("cm_when", lambda d: d.strftime("%d %b %Y %H:%M UTC") if d else "never")


@router.get("/", response_class=HTMLResponse)
def classroom_page(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        groups = cs.classroom_overview(s)
        lessons = {g["chat"].chat_id: cs.list_lessons(s, g["chat"].chat_id, limit=60) for g in groups}
        counts = {g["chat"].chat_id: cs.lesson_status_counts(s, g["chat"].chat_id) for g in groups}
        s.expunge_all()
    return render(request, "cm_classroom.html", auth, role=role, groups=groups, lessons=lessons, counts=counts, sample=json.dumps(K.SAMPLE_LESSON, indent=2, ensure_ascii=False),
                  can_content=roles.can(role, "content.manage"), can_replace=roles.can(role, "class.replace_topic"), can_control=roles.can(role, "group.control"),
                  can_unlock=roles.can(role, "recovery.run"), can_schedule=roles.can(role, "schedule.manage"))


@router.get("/lesson/{plan_id}", response_class=HTMLResponse)
def lesson_page(plan_id: int, request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        d = cs.get_lesson(s, plan_id)
        if d is None:
            raise HTTPException(status_code=404, detail="not found")
        s.expunge_all()
    return render(request, "cm_lesson.html", auth, role=role, d=d, can_content=roles.can(role, "content.manage"), can_replace=roles.can(role, "class.replace_topic"))


def _run(back: str, auth: Auth, op, message: str):
    def action():
        with sync_session() as s:
            op(s, auth.actor.id, _role(s, auth) or "")
    return _guard(action, back, message)


@router.post("/lessons/create")
def create(chat_id: int = Form(...), lesson: str = Form(""), auth: Auth = Depends(csrf_protect)):
    try:
        raw = json.loads(lesson)
    except ValueError:
        return flash(_redirect(BASE + "/"), "The lesson must be valid JSON.", "error")
    try:
        with sync_session() as s:
            p, warnings = cs.create_lesson(s, auth.actor.id, _role(s, auth) or "", chat_id, raw)
            new_id = p.id
    except ValidationFailure as exc:
        return flash(_redirect(BASE + "/"), exc.user_message, "error")
    note = "The lesson is saved as a draft. Read it, then approve it so a class can use it."
    return flash(_redirect(f"{BASE}/lesson/{new_id}"), note + (" Note: " + " ".join(warnings)[:160] if warnings else ""), "ok")


@router.post("/lessons/generate")
def generate(chat_id: int = Form(...), topic: str = Form(""), hint: str = Form(""), auth: Auth = Depends(csrf_protect)):
    try:
        with sync_session() as s:
            p = cs.generate_lesson(s, auth.actor.id, _role(s, auth) or "", chat_id, topic, hint)
            new_id, flagged = p.id, p.status == "flagged"
    except ValidationFailure as exc:
        return flash(_redirect(BASE + "/"), exc.user_message, "error")
    note = "The AI helper wrote a draft. " + ("It was unsure about some parts, so it is flagged: check them before approving." if flagged else "Read it before you approve it.")
    return flash(_redirect(f"{BASE}/lesson/{new_id}"), note, "ok")


@router.post("/lesson/{plan_id}/update")
def update(plan_id: int, lesson: str = Form(""), auth: Auth = Depends(csrf_protect)):
    back = f"{BASE}/lesson/{plan_id}"
    try:
        raw = json.loads(lesson)
    except ValueError:
        return flash(_redirect(back), "The lesson must be valid JSON.", "error")
    return _run(back, auth, lambda s, a, r: cs.update_lesson(s, a, r, plan_id, raw), "Saved. It is a draft again: approve it when you are happy with it.")


@router.post("/lesson/{plan_id}/approve")
def approve(plan_id: int, checked_against: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/lesson/{plan_id}", auth, lambda s, a, r: cs.approve_lesson(s, a, r, plan_id, checked_against), "Approved. A class can now use this lesson.")


@router.post("/lesson/{plan_id}/flag")
def flag(plan_id: int, reason: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/lesson/{plan_id}", auth, lambda s, a, r: cs.flag_lesson(s, a, r, plan_id, reason), "Flagged. No class will use it until it is approved again.")


@router.post("/lesson/{plan_id}/skip")
def skip(plan_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: cs.skip_lesson(s, a, r, plan_id), "Skipped. It will not be used.")


@router.post("/lesson/{plan_id}/reopen")
def reopen(plan_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/lesson/{plan_id}", auth, lambda s, a, r: cs.reopen_lesson(s, a, r, plan_id), "Reopened as a draft.")


@router.post("/lesson/{plan_id}/schedule")
def schedule(plan_id: int, day: str = Form(""), auth: Auth = Depends(csrf_protect)):
    back = f"{BASE}/lesson/{plan_id}"
    try:
        chosen = date.fromisoformat(day.strip()) if day.strip() else None
    except ValueError:
        return flash(_redirect(back), "Use a date like 2026-11-20, or leave it empty to put the lesson back in the queue.", "error")
    return _run(back, auth, lambda s, a, r: cs.schedule_lesson(s, a, r, plan_id, chosen), "Saved." if chosen else "Back in the queue.")


@router.post("/replace-today")
def replace_today(chat_id: int = Form(...), plan_id: int = Form(...), auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: cs.replace_today(s, a, r, chat_id, plan_id), "Today's class will use this lesson. If the group was told another topic, it is told about the change.")


@router.post("/start-now")
def start_now(chat_id: int = Form(...), auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: cs.start_class_now(s, a, r, chat_id), "Queued. The class starts within a minute.")


@router.post("/unlock")
def unlock(chat_id: int = Form(...), auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: cs.unlock_now(s, a, r, chat_id), "Queued. The group is unlocked within a minute. A running class was paused.")


@router.post("/programme")
def programme(chat_id: int = Form(...), paused: str = Form("false"), auth: Auth = Depends(csrf_protect)):
    on = paused.lower() in ("1", "true", "on", "yes")
    return _run(BASE + "/", auth, lambda s, a, r: group_store.set_group_setting(s, a, r, chat_id, "class.paused", on),
                "The daily class is paused for this group." if on else "The daily class is on again.")
