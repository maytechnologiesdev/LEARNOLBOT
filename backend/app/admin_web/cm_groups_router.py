"""Dashboard pages for groups (Phase 2): the Groups list and one group's page.

Same login, session, CSRF and roles as cm_router.py. Every change goes through app/cm/group_store.py (role check + audit entry).
Per-group settings (schedule, threshold, assignment table, timezone) are the chat's own rows in the Phase 0 settings layers.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.admin_web.cm_router import _need, _role
from app.admin_web.router import Auth, _guard, csrf_protect, current, render, templates
from app.cm import group_rules as rules
from app.cm import group_store as gs
from app.cm import roles, store
from app.core.errors import ValidationFailure
from app.database.session import sync_session

router = APIRouter(prefix="/admin/cm/groups", include_in_schema=False)
BASE = "/admin/cm/groups"

templates.env.filters["cm_when"] = lambda d: d.strftime("%d %b %Y %H:%M UTC") if d else "never"


def _url(chat_id: int) -> str:
    return f"{BASE}/{chat_id}"


@router.get("/", response_class=HTMLResponse)
def groups_page(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        rows = gs.list_groups(s)
        s.expunge_all()
    return render(request, "cm_groups.html", auth, role=role, rows=rows)


@router.get("/{chat_id}", response_class=HTMLResponse)
def group_page(chat_id: int, request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        g = gs.get_group(s, chat_id)
        if g is None:
            raise HTTPException(status_code=404, detail="not found")
        s.expunge_all()
    return render(request, "cm_group.html", auth, role=role, g=g, can_group=roles.can(role, "group.manage"),
                  can_content=roles.can(role, "content.manage"), can_schedule=roles.can(role, "schedule.manage"),
                  can_override=roles.can(role, "override.apply"), welcome_max=rules.WELCOME_MAX)


def _run(chat_id: int, auth: Auth, op, message: str):
    def action():
        with sync_session() as s:
            op(s, auth.actor.id, _role(s, auth) or "")
    return _guard(action, _url(chat_id), message)


@router.post("/{chat_id}/active")
def set_active(chat_id: int, on: str = Form(""), auth: Auth = Depends(csrf_protect)):
    want = on == "1"
    return _run(chat_id, auth, lambda s, a, r: gs.set_active(s, a, r, chat_id, want),
                "Group management is on. The bot will check its rights within a minute." if want else "Group management is off. Nothing will run for this group.")


@router.post("/{chat_id}/disconnect")
def disconnect(chat_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(chat_id, auth, lambda s, a, r: gs.disconnect(s, a, r, chat_id), "Disconnected. All of this group's automation has stopped and its waiting jobs were cancelled.")


@router.post("/{chat_id}/reconnect")
def reconnect(chat_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(chat_id, auth, lambda s, a, r: gs.reconnect(s, a, r, chat_id), "Reconnected. Automation stays stopped until the preflight passes (within a minute).")


@router.post("/{chat_id}/welcome-enabled")
def welcome_enabled(chat_id: int, on: str = Form(""), auth: Auth = Depends(csrf_protect)):
    want = on == "1"
    return _run(chat_id, auth, lambda s, a, r: gs.set_welcome_enabled(s, a, r, chat_id, want), "Automatic welcome is on." if want else "Automatic welcome is off.")


@router.post("/{chat_id}/welcome-text")
def welcome_text(chat_id: int, text: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(chat_id, auth, lambda s, a, r: gs.set_welcome_text(s, a, r, chat_id, text), "Welcome message saved." if text.strip() else "Back to the default welcome message.")


@router.post("/{chat_id}/welcome-send")
def welcome_send(chat_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(chat_id, auth, lambda s, a, r: gs.send_welcome_now(s, a, r, chat_id), "The welcome message is queued. It is sent within a minute.")


@router.post("/{chat_id}/restriction")
def restriction(chat_id: int, on: str = Form(""), auth: Auth = Depends(csrf_protect)):
    want = on == "1"
    return _run(chat_id, auth, lambda s, a, r: gs.set_restriction(s, a, r, chat_id, want),
                "Classroom lock is on. The bot now needs the 'restrict members' right too." if want else "Classroom lock is off. The bot no longer needs 'restrict members'.")


@router.post("/{chat_id}/check")
def check_queue(chat_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(chat_id, auth, lambda s, a, r: gs.queue_check(s, a, r, chat_id), "A check is queued. It runs within a minute.")


@router.post("/{chat_id}/check-now")
def check_now(chat_id: int, auth: Auth = Depends(csrf_protect)):
    """A live preflight from the web process (needs the bot token here too), so the answer is on the page at once."""
    def action():
        with sync_session() as s:
            roles.require(_role(s, auth) or "", "group.manage")
            if gs.get_group(s, chat_id) is None:
                raise ValidationFailure("That group is not registered.")
        try:
            gs.check_now_sync(chat_id)
        except ValidationFailure:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ValidationFailure(f"The check could not run: {type(exc).__name__}.") from None
    return _guard(action, _url(chat_id), "Checked. The status below is up to date.")


@router.post("/{chat_id}/timezone")
def timezone_set(chat_id: int, timezone_name: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(chat_id, auth, lambda s, a, r: store.set_chat_timezone(s, a, r, chat_id, timezone_name.strip()), "Timezone saved. This group's schedule can now run.")


@router.post("/{chat_id}/setting")
def setting(chat_id: int, key: str = Form(""), value: str = Form(""), override: str = Form(""), clear: str = Form(""), auth: Auth = Depends(csrf_protect)):
    def op(s, actor, role):
        if clear:
            gs.clear_group_setting(s, actor, role, chat_id, key, bool(override))
            return
        raw = value
        if key == "assignment_table":
            try:
                raw = json.loads(value)
            except ValueError:
                raise ValidationFailure("The assignment table must be valid JSON.") from None
        gs.set_group_setting(s, actor, role, chat_id, key, raw, bool(override))
    return _run(chat_id, auth, op, "Cleared. This group uses the default again." if clear else "Saved for this group.")
