"""Dashboard pages for the mock tests and examinations (Phase 7): the Tests page (per group: the settings, the upcoming and recent tests with participation, the
controls) and one page per test (questions, the controls, who took it, the group's messages).

Same login, session, CSRF and roles as cm_router.py. Every change goes through app/cm/test_store.py (role check + audit entry). Scheduling, rescheduling, editing or
rebuilding the questions and the settings need 'test.manage' (Owner, Editor); starting now, stopping, extending, cancelling, releasing the results, allowing a retake and
pausing need 'test.run' (Owner, Moderator). Learner names appear here for admins only, never next to a mistake in the group.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.admin_web.cm_router import _need, _role
from app.admin_web.router import Auth, _guard, _redirect, csrf_protect, current, flash, render, templates
from app.cm import roles
from app.cm import test_store as st
from app.database.session import sync_session

router = APIRouter(prefix="/admin/cm/tests", include_in_schema=False)
BASE = "/admin/cm/tests"

templates.env.filters.setdefault("cm_when", lambda d: d.strftime("%d %b %Y %H:%M UTC") if d else "never")
templates.env.filters.setdefault("cm_score", lambda s: "-" if s is None else f"{round(s)}%")


def _can(role) -> dict:
    return {"can_manage": roles.can(role, "test.manage"), "can_run": roles.can(role, "test.run")}


@router.get("/", response_class=HTMLResponse)
def tests_page(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        groups = st.overview(s)
        s.expunge_all()
    return render(request, "cm_tests.html", auth, role=role, groups=groups, **_can(role))


@router.get("/{test_id}", response_class=HTMLResponse)
def test_page(test_id: int, request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        d = st.detail(s, test_id)
        if d is None:
            raise HTTPException(status_code=404, detail="not found")
        s.expunge_all()
    return render(request, "cm_test.html", auth, role=role, d=d, **_can(role))


def _run(back: str, auth: Auth, op, message: str):
    def action():
        with sync_session() as s:
            op(s, auth.actor.id, _role(s, auth) or "")
    return _guard(action, back, message)


@router.post("/schedule")
def schedule(chat_id: int = Form(...), kind: str = Form(""), day: str = Form(""), clock: str = Form(""), duration: str = Form(""), pass_mark: str = Form(""),
             window_hours: str = Form(""), questions: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: st.schedule_test(s, a, r, chat_id, kind, day, clock, duration, pass_mark, window_hours, questions),
                "Scheduled. The questions are built a day before it opens, or write them on the test's page.")


@router.post("/programme")
def programme(chat_id: int = Form(...), paused: str = Form("false"), auth: Auth = Depends(csrf_protect)):
    on = paused.lower() in ("1", "true", "on", "yes")
    return _run(BASE + "/", auth, lambda s, a, r: st.set_paused(s, a, r, chat_id, on),
                "Mock tests and examinations are paused for this group." if on else "Mock tests and examinations are on again.")


@router.post("/setting")
def setting(chat_id: int = Form(...), key: str = Form(""), value: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: st.set_test_setting(s, a, r, chat_id, key, value), "Saved for this group.")


@router.post("/{test_id}/reschedule")
def reschedule(test_id: int, day: str = Form(""), clock: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/{test_id}", auth, lambda s, a, r: st.reschedule(s, a, r, test_id, day, clock), "Moved. The group is told the new time if it had already been announced.")


@router.post("/{test_id}/params")
def params(test_id: int, duration: str = Form(""), pass_mark: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/{test_id}", auth, lambda s, a, r: st.update_test(s, a, r, test_id, duration, pass_mark), "Saved.")


@router.post("/{test_id}/extend")
def extend(test_id: int, hours: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/{test_id}", auth, lambda s, a, r: st.extend(s, a, r, test_id, hours), "Extended. The group is told.")


@router.post("/{test_id}/cancel")
def cancel(test_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: st.cancel(s, a, r, test_id), "Cancelled. Its link no longer works.")


@router.post("/{test_id}/start")
def start(test_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/{test_id}", auth, lambda s, a, r: st.start_now(s, a, r, test_id), "Queued. The test opens and its button is posted within a minute.")


@router.post("/{test_id}/stop")
def stop(test_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/{test_id}", auth, lambda s, a, r: st.stop_now(s, a, r, test_id), "Stopped. Nobody can start it now, and everyone still answering was handed in.")


@router.post("/{test_id}/release")
def release(test_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/{test_id}", auth, lambda s, a, r: st.release_now(s, a, r, test_id), "Queued. The summary, the leaderboard and the private reports go out within a minute.")


@router.post("/{test_id}/retake")
def retake(test_id: int, learner_id: str = Form(""), everyone: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/{test_id}", auth, lambda s, a, r: st.allow_retake(s, a, r, test_id, learner_id, everyone), "Allowed: one more attempt. The better attempt counts.")


@router.post("/{test_id}/regenerate")
def regenerate(test_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/{test_id}", auth, lambda s, a, r: st.regenerate(s, a, r, test_id), "The questions were chosen again from the lessons taught in the cycle.")


@router.post("/{test_id}/edit")
def edit(test_id: int, questions: str = Form(""), auth: Auth = Depends(csrf_protect)):
    back = f"{BASE}/{test_id}"
    try:
        raw = st._json(questions)
    except Exception:  # noqa: BLE001
        return flash(_redirect(back), "The questions must be valid JSON.", "error")
    return _run(back, auth, lambda s, a, r: st.edit_questions(s, a, r, test_id, raw), "Saved. These are the questions learners will receive.")
