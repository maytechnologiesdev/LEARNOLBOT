"""Dashboard page for the Sound of the Day lesson in the group (Phase 6). The sound bank itself (new, generate, edit, check, approve, schedule,
preview) is the Channel posts page with its third tab, "Sounds". This page is the group side: whether the lesson is on, the lessons waiting to be
continued, the recent lessons with their result, and the controls.

Same login, session, CSRF and roles as cm_router.py. Every change goes through app/cm/sound_store.py (role check + audit entry). Starting a lesson,
continuing one and pausing the lesson need 'sound.run' (Owner, Moderator). Learner names never appear here: a lesson's result is counts only.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse

from app.admin_web.cm_router import _need, _role
from app.admin_web.router import Auth, _guard, csrf_protect, current, render
from app.cm import roles
from app.cm import sound_store as st
from app.database.session import sync_session

router = APIRouter(prefix="/admin/cm/sounds", include_in_schema=False)
BASE = "/admin/cm/sounds"


@router.get("/", response_class=HTMLResponse)
def sounds_page(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        groups = st.overview(s)
        choices = st.choices(s)
        s.expunge_all()
    return render(request, "cm_sounds.html", auth, role=role, groups=groups, choices=choices, can_run=roles.can(role, "sound.run"))


def _run(auth: Auth, op, message: str):
    def action():
        with sync_session() as s:
            op(s, auth.actor.id, _role(s, auth) or "")
    return _guard(action, BASE + "/", message)


@router.post("/start")
def start(chat_id: int = Form(...), sound_id: str = Form(""), auth: Auth = Depends(csrf_protect)):
    sid = int(sound_id) if sound_id.strip().isdigit() else None
    return _run(auth, lambda s, a, r: st.start_lesson_now(s, a, r, chat_id, sid), "Queued. The lesson is announced and begins within a minute.")


@router.post("/continue")
def continue_(progress_id: int = Form(...), with_sound: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(auth, lambda s, a, r: st.continue_lesson(s, a, r, progress_id, with_todays_sound=with_sound == "1"),
                "Queued. The lesson carries on from the section where it stopped within a minute.")


@router.post("/drop")
def drop(progress_id: int = Form(...), auth: Auth = Depends(csrf_protect)):
    return _run(auth, lambda s, a, r: st.drop_progress(s, a, r, progress_id), "Dropped. It stays in the history.")


@router.post("/programme")
def programme(chat_id: int = Form(...), paused: str = Form(""), auth: Auth = Depends(csrf_protect)):
    on = paused == "true"
    return _run(auth, lambda s, a, r: st.set_lesson_paused(s, a, r, chat_id, on), "The Sound of the Day lesson is paused." if on else "The Sound of the Day lesson is on.")
