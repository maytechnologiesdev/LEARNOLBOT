"""Dashboard pages for the channel and group module (Phase 0): Overview, Alerts, Audit log, Settings, Team.

Same login, session and CSRF as the rest of /admin. What a person may do comes from their channel-module role
(Owner / Editor / Moderator, app/cm/roles.py): the Super Admin is the Owner; others are looked up in cm_admins.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from app.admin_web.router import Auth, _guard, csrf_protect, current, render
from app.cm import centre_rules as CR
from app.cm import constants as C
from app.cm import assign_store, channel_store, class_store, group_store, health, report_store, roles, session_store, sound_store, store, test_store
from app.cm import settings_layers as layers
from app.core.errors import ValidationFailure
from app.database.models import AdminAuditLog, CmAdmin, CmAlert, CmChat, CmJob
from app.database.session import sync_session

router = APIRouter(prefix="/admin/cm", include_in_schema=False)


def _role(session, auth: Auth) -> str | None:
    return store.role_for(session, web_username=auth.username, is_super=auth.actor.is_super)


def _need(role: str | None, capability: str) -> None:
    if not roles.can(role, capability):
        raise HTTPException(status_code=403, detail="forbidden")


@router.get("/", response_class=HTMLResponse)
def overview(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        items = health.components({**store.counts(s), **channel_store.channel_counts(s), **group_store.group_counts(s), **session_store.session_counts(s), **class_store.class_counts(s), **assign_store.assign_counts(s), **sound_store.sound_counts(s), **test_store.test_counts(s), **report_store.report_counts(s)})
        from app.cm import launch_store as ls
        page = ls.health_page(s, store.now_utc())
        chats = list(s.scalars(select(CmChat).order_by(CmChat.chat_id.desc())))
        open_alerts = list(s.scalars(select(CmAlert).where(CmAlert.status != "resolved").order_by(CmAlert.last_seen_at.desc()).limit(5)))
        dead = list(s.scalars(select(CmJob).where(CmJob.status == "dead").order_by(CmJob.job_id.desc()).limit(5)))
        s.expunge_all()
    head = max((health.headline(items), CR.headline(page["areas"])), key=CR._RANK.__getitem__)           # the worse of the old tiles and the seven areas
    return render(request, "cm_overview.html", auth, role=role, items=items, headline=head, areas=page["areas"],
                  chats=chats, open_alerts=open_alerts, dead=dead, can_schedule=roles.can(role, "schedule.manage"))


@router.post("/chats/timezone")
def chat_timezone(chat_id: int = Form(...), timezone_name: str = Form(""), auth: Auth = Depends(csrf_protect)):
    def action():
        with sync_session() as s:
            store.set_chat_timezone(s, auth.actor.id, _role(s, auth) or "", chat_id, timezone_name.strip())
    return _guard(action, "/admin/cm/", "Timezone saved. This chat's schedule can now run.")


@router.get("/alerts", response_class=HTMLResponse)
def alerts_page(request: Request, show: str = "open", auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "alerts.view")
        q = select(CmAlert).order_by(CmAlert.last_seen_at.desc()).limit(200)
        q = q.where(CmAlert.status == "resolved") if show == "resolved" else q.where(CmAlert.status != "resolved")
        rows = list(s.scalars(q))
        s.expunge_all()
    return render(request, "cm_alerts.html", auth, rows=rows, show=show, can_manage=roles.can(role, "alerts.manage"))


@router.post("/alerts/{alert_id}")
def alert_do(alert_id: int, action: str = Form(""), note: str = Form(""), auth: Auth = Depends(csrf_protect)):
    def run():
        with sync_session() as s:
            store.alert_action(s, auth.actor.id, _role(s, auth) or "", alert_id, action, note)
    return _guard(run, "/admin/cm/alerts", "Done.")


def _audit_query(actor: str, action: str, chat: str, days: int, date_from: str = "", date_to: str = ""):
    since, until = CR.audit_window(datetime.now(timezone.utc), days, date_from, date_to)
    q = select(AdminAuditLog).where(AdminAuditLog.action.like("cm.%"), AdminAuditLog.occurred_at >= since)
    if until is not None:
        q = q.where(AdminAuditLog.occurred_at < until)
    if actor.strip():
        q = q.where(AdminAuditLog.actor == actor.strip())
    if action.strip():
        q = q.where(AdminAuditLog.action.like(f"{action.strip()[:40]}%"))
    if chat.strip().lstrip("-").isdigit():                                  # Phase 9: everything that touched one chat (its ID is in the target)
        q = q.where(AdminAuditLog.target.like(f"%{chat.strip()}%"))
    return q.order_by(AdminAuditLog.occurred_at.desc())


@router.get("/audit", response_class=HTMLResponse)
def audit_page(request: Request, actor: str = "", action: str = "", chat: str = "", days: int = 30, date_from: str = "", date_to: str = "", auth: Auth = Depends(current)):
    with sync_session() as s:
        _need(_role(s, auth), "audit.read")
        rows = list(s.scalars(_audit_query(actor, action, chat, days, date_from, date_to).limit(300)))
        s.expunge_all()
    return render(request, "cm_audit.html", auth, rows=rows, actor=actor, action=action, chat=chat, days=days, date_from=date_from, date_to=date_to)


@router.get("/audit/export")
def audit_export(actor: str = "", action: str = "", chat: str = "", days: int = 30, date_from: str = "", date_to: str = "", auth: Auth = Depends(current)):
    """Phase 9: the filtered audit log as a CSV (every cell made safe for a spreadsheet). The Owner only, like the page."""
    import csv
    import io

    from fastapi.responses import Response

    from app.cm import report_rules as RR

    with sync_session() as s:
        _need(_role(s, auth), "audit.read")
        rows = list(s.scalars(_audit_query(actor, action, chat, days, date_from, date_to).limit(5000)))
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["when_utc", "who", "action", "target", "before", "after"])
        for r in rows:
            w.writerow([RR.csv_safe(c) for c in (r.occurred_at.isoformat(), r.actor, r.action, r.target, r.before or "", r.after or "")])
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="cm-audit.csv"', "Cache-Control": "no-store"})


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, chat: str = "", auth: Auth = Depends(current)):
    with sync_session() as s:
        role = _role(s, auth)
        _need(role, "view.overview")
        chat_id = int(chat) if chat.lstrip("-").isdigit() else None
        values = store.effective(s, chat_id)
        chats = list(s.scalars(select(CmChat).order_by(CmChat.chat_id.desc())))
        team = list(s.scalars(select(CmAdmin).where(CmAdmin.is_active.is_(True)).order_by(CmAdmin.admin_id)))
        s.expunge_all()
    fields = [(k, values.get(k)) for k in layers.VALIDATORS]
    return render(request, "cm_settings.html", auth, role=role, chat_id=chat_id, chats=chats, fields=fields, team=team,
                  roles_list=C.ROLES, can_global=roles.can(role, "settings.global.write"),
                  can_chat=roles.can(role, "schedule.manage"), can_override=roles.can(role, "override.apply"),
                  can_admins=roles.can(role, "admins.manage"))


@router.post("/settings")
def save_setting(key: str = Form(""), value: str = Form(""), chat: str = Form(""), override: str = Form(""),
                 clear: str = Form(""), auth: Auth = Depends(csrf_protect)):
    chat_id = int(chat) if chat.lstrip("-").isdigit() else None
    back = f"/admin/cm/settings?chat={chat}" if chat else "/admin/cm/settings"

    def action():
        import json
        with sync_session() as s:
            role = _role(s, auth) or ""
            if clear:
                store.clear_setting(s, auth.actor.id, role, key, chat_id, bool(override))
                return
            raw = value
            if key == "assignment_table":
                try:
                    raw = json.loads(value)
                except ValueError:
                    raise ValidationFailure("The assignment table must be valid JSON.") from None
            store.set_setting(s, auth.actor.id, role, key, raw, chat_id, bool(override))
    return _guard(action, back, "Saved." if not clear else "Cleared.")


@router.post("/team")
def team_set(name: str = Form(""), new_role: str = Form(""), telegram_id: str = Form(""), web_username: str = Form(""),
             auth: Auth = Depends(csrf_protect)):
    def action():
        tid = int(telegram_id) if telegram_id.strip().lstrip("-").isdigit() else None
        with sync_session() as s:
            store.set_admin(s, auth.actor.id, _role(s, auth) or "", name.strip(), new_role, tid, web_username.strip().lower() or None)
    return _guard(action, "/admin/cm/settings", "Team updated.")


@router.post("/team/{admin_id}/remove")
def team_remove(admin_id: int, auth: Auth = Depends(csrf_protect)):
    def action():
        with sync_session() as s:
            store.deactivate_admin(s, auth.actor.id, _role(s, auth) or "", admin_id)
    return _guard(action, "/admin/cm/settings", "Removed.")
