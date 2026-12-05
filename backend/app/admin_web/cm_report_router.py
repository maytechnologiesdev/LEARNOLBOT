"""Dashboard pages for the reports and leaderboards (Phase 8) and for retention and deletion: the Reports page (per group: the settings, the runs, the controls), one page per run
(the analytics, the leaderboard, the private reports and their delivery, the group's messages), CSV exports, and the Data page (retention runs, the deletion log, deletion on request).

Same login, session, CSRF and roles as cm_router.py. Every change goes through app/cm/report_store.py (role check + audit entry). Settings need 'report.manage' (Owner, Editor); building,
posting, sending and pausing need 'report.run' (Owner, Moderator); learner names and IDs (the private reports, the leaderboard rows, their export) need 'report.personal' (Owner,
Moderator); retention and deletion need 'data.manage' (Owner). The group analytics never contain a learner.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from app.admin_web.cm_router import _need, _role
from app.admin_web.router import Auth, _guard, csrf_protect, current, render, templates
from app.cm import report_rules as RR
from app.cm import report_store as st
from app.cm import roles
from app.database.session import sync_session

router = APIRouter(prefix="/admin/cm/reports", include_in_schema=False)
data_router = APIRouter(prefix="/admin/cm/data", include_in_schema=False)
BASE, DATA = "/admin/cm/reports", "/admin/cm/data"

templates.env.filters.setdefault("cm_when", lambda d: d.strftime("%d %b %Y %H:%M UTC") if d else "never")


def _can(role) -> dict:
    return {"can_manage": roles.can(role, "report.manage"), "can_run": roles.can(role, "report.run"), "can_personal": roles.can(role, "report.personal"), "can_data": roles.can(role, "data.manage")}


def _run(back: str, auth: Auth, op, message: str):
    def action():
        with sync_session() as s:
            op(s, auth.actor.id, _role(s, auth) or "")
    return _guard(action, back, message)


@router.get("/", response_class=HTMLResponse)
def reports_page(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "report.view")
        groups = st.overview(s)
        s.expunge_all()
    return render(request, "cm_reports.html", auth, role=role, groups=groups, PL=RR.PERIOD_LABELS, **_can(role))


@router.get("/run/{run_id}", response_class=HTMLResponse)
def run_page(run_id: int, request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "report.view")
        d = st.detail(s, run_id, roles.can(role, "report.personal"))
        if d is None:
            raise HTTPException(status_code=404, detail="not found")
        s.expunge_all()
    return render(request, "cm_report_run.html", auth, role=role, d=d, SL=RR.SOURCE_LABELS, **_can(role))


@router.get("/export/{what}")
def export(what: str, chat_id: int, kind: str = "", key: str = "", auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        name, text = st.export_csv(s, auth.actor.id, role or "", what, chat_id, kind, key)
    return Response(content=text, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@router.post("/setting")
def setting(chat_id: int = Form(...), key: str = Form(""), value: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: st.set_report_setting(s, a, r, chat_id, key, value), "Saved for this group.")


@router.post("/programme")
def programme(chat_id: int = Form(...), paused: str = Form("false"), auth: Auth = Depends(csrf_protect)):
    on = paused.lower() in ("1", "true", "on", "yes")
    return _run(BASE + "/", auth, lambda s, a, r: st.set_paused(s, a, r, chat_id, on), "Reports are paused for this group." if on else "Reports are on again.")


@router.post("/build")
def build(chat_id: int = Form(...), kind: str = Form("week"), key: str = Form(""), auth: Auth = Depends(csrf_protect)):
    return _run(BASE + "/", auth, lambda s, a, r: st.build_now(s, a, r, chat_id, kind, key), "Queued. The numbers are worked out, then the review is posted and the private reports are sent, within a minute or two.")


@router.post("/run/{run_id}/post")
def post_again(run_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/run/{run_id}", auth, lambda s, a, r: st.post_again(s, a, r, run_id), "Queued. The review and leaderboard are posted in the group within a minute.")


@router.post("/run/{run_id}/send")
def send(run_id: int, auth: Auth = Depends(csrf_protect)):
    return _run(f"{BASE}/run/{run_id}", auth, lambda s, a, r: st.send_now(s, a, r, run_id), "Queued. Private reports not yet sent go out within a few minutes.")


# ------------------------------------------------------------------ retention and deletion
@data_router.get("/", response_class=HTMLResponse)
def data_page(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "report.view")
        d = st.data_overview(s)
        s.expunge_all()
    return render(request, "cm_data.html", auth, role=role, d=d, **_can(role))


@data_router.post("/retention")
def retention(auth: Auth = Depends(csrf_protect)):
    return _run(DATA + "/", auth, lambda s, a, r: st.run_retention_now(s, a, r), "Queued. Retention runs within a minute; the result appears below.")


@data_router.post("/months")
def months(chat_id: str = Form(""), value: str = Form(""), auth: Auth = Depends(csrf_protect)):
    cid = int(chat_id) if chat_id.strip().lstrip("-").isdigit() else None
    return _run(DATA + "/", auth, lambda s, a, r: st.set_retention_months(s, a, r, cid, value), "Saved. It applies at the next retention run.")


@data_router.post("/delete")
def delete(learner_id: str = Form(""), chat_id: str = Form(""), confirm: str = Form(""), auth: Auth = Depends(csrf_protect)):
    def op(s, a, r):
        if confirm.strip() != str(learner_id).strip():
            from app.core.errors import ValidationFailure
            raise ValidationFailure("To confirm, type the learner's ID again in the confirmation box.")
        st.request_deletion_admin(s, a, r, learner_id, chat_id)
    return _run(DATA + "/", auth, op, "Queued. The learner's records are removed within a minute and the request is logged below.")


@data_router.post("/replay")
def replay(auth: Auth = Depends(csrf_protect)):
    return _run(DATA + "/", auth, lambda s, a, r: st.replay_deletions(s, a, r), "Every finished deletion was carried out again on the records that existed when it was done.")
