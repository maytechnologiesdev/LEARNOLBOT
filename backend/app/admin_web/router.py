"""The admin website (server-rendered Jinja2 + small JS that polls for live updates). Mounted at /admin.

Handlers are thin: authenticate -> call a service -> redirect with a flash message. All writes go through the same
services the Telegram admin bot uses, so rules and audit entries are identical. Routes are plain `def` (run in
FastAPI's thread pool) because the services use the synchronous engine.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from starlette.middleware.base import BaseHTTPMiddleware

from app.activation.service import ActivationService
from app.administration.notifications import AdminNotificationService
from app.admin_web import accounts, queries, security
from app.core.config import get_settings
from app.core.errors import ValidationFailure
from app.core.queue import get_queue
from app.core.settings_service import SettingsService
from app.database.models import AdminWebAccount
from app.database.session import sync_session
from app.payments.service import PaymentService
from app.subscriptions import money, months
from app.subscriptions.codes import display_code
from app.subscriptions.rules import Actor
from app.subscriptions.service import SubscriptionService

BASE = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE / "templates"))
templates.env.filters["naira"] = money.format_naira
templates.env.filters["naira_plain"] = money.naira_plain
templates.env.filters["lagos"] = lambda d: months.format_expiry(d) if d else "-"
templates.env.filters["lagos_date"] = lambda d: months.format_date(d) if d else "-"
router = APIRouter(prefix="/admin", include_in_schema=False)

# Editable on the Settings page: (setting key, label, minimum, maximum)
LIMIT_FIELDS = (("activation_max_failed_attempts", "Wrong codes allowed before lock", 1, 20),
                ("activation_attempt_window_minutes", "Lock length / counting window (minutes)", 5, 1440),
                ("activation_code_expiry_hours", "Activation code lifetime (hours)", 1, 168))


class AdminHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/admin"):
            response.headers.update({
                "Cache-Control": "no-store", "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow",
                "Content-Security-Policy": "default-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'; form-action 'self'"})
        return response


def mount(app) -> None:
    app.add_middleware(AdminHeadersMiddleware)
    app.mount("/admin/static", StaticFiles(directory=str(BASE / "static")), name="admin_static")
    app.include_router(router)
    from app.admin_web.cm_router import router as cm_router     # Phase 0: channel and group module pages
    app.include_router(cm_router)
    from app.admin_web.cm_channel_router import router as cm_channel_router     # Phase 1: Word and Idiom of the Day
    app.include_router(cm_channel_router)
    from app.admin_web.cm_groups_router import router as cm_groups_router     # Phase 2: groups
    app.include_router(cm_groups_router)
    from app.admin_web.cm_sessions_router import router as cm_sessions_router     # Phase 3: teaching sessions
    app.include_router(cm_sessions_router)
    from app.admin_web.cm_class_router import router as cm_class_router     # Phase 4: the daily class
    app.include_router(cm_class_router)
    from app.admin_web.cm_assign_router import router as cm_assign_router     # Phase 5: take-away assignments
    app.include_router(cm_assign_router)
    from app.admin_web.cm_sound_router import router as cm_sound_router     # Phase 6: Sound of the Day lessons
    app.include_router(cm_sound_router)
    from app.admin_web.cm_test_router import router as cm_test_router     # Phase 7: mock tests and examinations
    app.include_router(cm_test_router)
    from app.admin_web.cm_report_router import data_router as cm_data_router, router as cm_report_router     # Phase 8: reports, leaderboards, retention
    app.include_router(cm_report_router)
    app.include_router(cm_data_router)
    from app.admin_web.cm_launch_router import router as cm_launch_router     # Phase 9: Health Centre, Recovery, Launch
    app.include_router(cm_launch_router)


# ------------------------------------------------------------------ auth
@dataclass
class Auth:
    username: str
    actor: Actor
    session: dict


def _secret() -> str:
    return get_settings().admin_web_session_secret


def _redirect(url: str, status: int = 303) -> RedirectResponse:
    return RedirectResponse(url, status_code=status)


def current(request: Request) -> Auth:
    data = security.read_session(_secret(), request.cookies.get(security.COOKIE_NAME))
    if data is None:
        raise HTTPException(status_code=303, headers={"Location": "/admin/login"})
    with sync_session() as s:
        acct = s.scalar(select(AdminWebAccount).where(AdminWebAccount.username == data["u"]))
        if acct is None or not acct.is_active or acct.session_version != data["v"]:
            raise HTTPException(status_code=303, headers={"Location": "/admin/login"})
        return Auth(acct.username, accounts.actor_for(acct), data)


def api_current(request: Request) -> Auth:
    try:
        return current(request)
    except HTTPException:
        raise HTTPException(status_code=401, detail="unauthorized") from None


def csrf_protect(request: Request, auth: Auth = Depends(current), csrf: str = Form("")) -> Auth:
    if not security.csrf_ok(_secret(), auth.session, csrf):
        raise HTTPException(status_code=403, detail="forbidden")
    return auth


def flash(response, message: str, kind: str = "ok"):
    response.set_cookie(security.FLASH_COOKIE, security.sign_blob(_secret(), {"m": message[:300], "k": kind}), max_age=60,
                        httponly=True, samesite="strict", secure=get_settings().is_production, path="/admin")
    return response


def render(request: Request, name: str, auth: Auth | None, **ctx):
    note = security.read_blob(_secret(), request.cookies.get(security.FLASH_COOKIE))
    base = {"auth": auth, "csrf": security.csrf_token(_secret(), auth.session) if auth else "", "flash": note,
            "path": request.url.path, "contact_url": get_settings().payment_contact_url}
    response = templates.TemplateResponse(request, name, {**base, **ctx})
    if note:
        response.delete_cookie(security.FLASH_COOKIE, path="/admin")
    return response


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise HTTPException(status_code=404, detail="not found") from None


def _guard(action, back: str, ok_message: str):
    """Run a service call; a ValidationFailure becomes a red flash message on the page the admin came from."""
    try:
        action()
    except ValidationFailure as exc:
        return flash(_redirect(back), exc.user_message, "error")
    return flash(_redirect(back), ok_message, "ok")


# ------------------------------------------------------------------ login / logout
@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    token = security.sign_blob(_secret(), {"login": 1, "exp": int(time.time()) + 900})
    return render(request, "login.html", None, ltoken=token, configured=bool(_secret()))


@router.post("/login")
def login(request: Request, username: str = Form(""), password: str = Form(""), ltoken: str = Form("")):
    blob = security.read_blob(_secret(), ltoken)
    if not _secret() or not blob or blob.get("login") != 1 or int(blob.get("exp", 0)) < time.time():
        return flash(_redirect("/admin/login"), "Please try again.", "error")
    with sync_session() as s:
        acct = accounts.authenticate(s, username, password)
        result = (acct.username, acct.session_version) if acct else None
    if result is None:
        return flash(_redirect("/admin/login"), "Invalid username or password.", "error")      # one message for every failure
    token = security.make_session(_secret(), result[0], result[1], get_settings().admin_web_session_minutes)
    response = _redirect("/admin/")
    response.set_cookie(security.COOKIE_NAME, token, max_age=get_settings().admin_web_session_minutes * 60, httponly=True,
                        samesite="strict", secure=get_settings().is_production, path="/admin")
    return response


@router.post("/logout")
def logout(auth: Auth = Depends(csrf_protect)):
    response = _redirect("/admin/login")
    response.delete_cookie(security.COOKIE_NAME, path="/admin")
    return response


# ------------------------------------------------------------------ pages
@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        stats = queries.summary(s)
        notes = AdminNotificationService(s).recent(8)
    return render(request, "dashboard.html", auth, stats=stats, notes=notes)


@router.get("/payments", response_class=HTMLResponse)
def payments(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        rows, recent = queries.open_requests(s), queries.recent_requests(s)
        sep = bool(SettingsService(s).get("separation_of_duties"))
    return render(request, "payments.html", auth, rows=rows, recent=recent, today=months.to_lagos(datetime.now(timezone.utc)).date().isoformat(), sep=sep)


@router.post("/payments/{request_id}/verify")
def verify(request_id: str, bank_reference: str = Form(""), amount: str = Form(""), paid_on: str = Form(""),
           auth: Auth = Depends(csrf_protect)):
    rid = _uuid(request_id)

    def action():
        try:
            day = date.fromisoformat(paid_on)
        except ValueError:
            raise ValidationFailure("Enter the payment date.") from None
        with sync_session() as s:
            PaymentService(s).verify(auth.actor, rid, bank_reference=bank_reference, amount_kobo=money.naira_to_kobo(amount), paid_on=day)
    return _guard(action, "/admin/payments", "Payment verified. You can now issue the activation code.")


@router.post("/payments/{request_id}/cancel")
def cancel(request_id: str, reason: str = Form(""), auth: Auth = Depends(csrf_protect)):
    rid = _uuid(request_id)

    def action():
        with sync_session() as s:
            PaymentService(s).cancel(auth.actor, rid, reason)
    return _guard(action, "/admin/payments", "Request cancelled.")


@router.post("/payments/{request_id}/issue", response_class=HTMLResponse)
def issue(request: Request, request_id: str, auth: Auth = Depends(csrf_protect)):
    """The ONLY place a plaintext code ever exists: rendered once in this response, never stored, never redirected."""
    rid = _uuid(request_id)
    try:
        with sync_session() as s:
            issued = ActivationService(s).issue(auth.actor, rid)
            from app.database.models import PaymentRequest
            req = s.get(PaymentRequest, rid)
            info = {"reference": req.reference, "telegram_id": req.telegram_id, "username": req.username_snapshot}
    except ValidationFailure as exc:
        return flash(_redirect("/admin/payments"), exc.user_message, "error")
    response = render(request, "code_issued.html", auth, code=display_code(issued.plaintext), expires=issued.expires_at,
                      reissued=issued.reissued, info=info)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@router.get("/codes", response_class=HTMLResponse)
def codes(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        rows = queries.codes_list(s)
    return render(request, "codes.html", auth, rows=rows, now=datetime.now(timezone.utc))


@router.post("/codes/{code_id}/revoke")
def revoke(code_id: str, reason: str = Form(""), auth: Auth = Depends(csrf_protect)):
    cid = _uuid(code_id)

    def action():
        with sync_session() as s:
            ActivationService(s).revoke(auth.actor, cid, reason)
    return _guard(action, "/admin/codes", "Code revoked.")


@router.get("/subscriptions", response_class=HTMLResponse)
def subscriptions(request: Request, q: str = "", auth: Auth = Depends(current)):
    with sync_session() as s:
        rows = queries.subscriptions_list(s, q)
    return render(request, "subscriptions.html", auth, rows=rows, q=q)


@router.post("/subscriptions/grant")
def grant(telegram_id: str = Form(""), n_months: str = Form("3"), reason: str = Form(""), auth: Auth = Depends(csrf_protect)):
    def action():
        if not telegram_id.strip().isdigit() or not n_months.strip().isdigit():
            raise ValidationFailure("Enter the learner's Telegram ID and a number of months.")
        with sync_session() as s:
            sub = SubscriptionService(s).manual_grant(auth.actor, int(telegram_id), int(n_months), reason)
            expires = sub.expires_at
        get_queue().enqueue("billing.notify_learner", {"telegram_id": int(telegram_id), "kind": "granted", "expires_at": expires.isoformat()},
                            idempotency_key=f"grant:{telegram_id}:{expires:%Y%m%d%H%M%S}")
    return _guard(action, "/admin/subscriptions", "Pro granted.")


@router.get("/locked", response_class=HTMLResponse)
def locked(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        active, history = queries.lockouts(s)
    return render(request, "locked.html", auth, active=active, history=history)


@router.post("/locked/{lockout_id}/reset")
def reset_lock(lockout_id: str, note: str = Form(""), auth: Auth = Depends(csrf_protect)):
    lid = _uuid(lockout_id)

    def action():
        with sync_session() as s:
            row = ActivationService(s).reset_lockout(auth.actor, lid, note)
            tg = row.telegram_id
        get_queue().enqueue("billing.notify_learner", {"telegram_id": tg, "kind": "reset"}, idempotency_key=f"reset:{lid}")
    return _guard(action, "/admin/locked", "Limit reset. The learner can try again.")


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, auth: Auth = Depends(current)):
    with sync_session() as s:
        plan, cfg = queries.pro_plan(s), SettingsService(s)
        values = {k: cfg.get(k) for k, *_ in LIMIT_FIELDS}
        instructions, sep = cfg.get("payment_instructions"), bool(cfg.get("separation_of_duties"))
        price = plan.price_kobo
    return render(request, "settings.html", auth, price=price, values=values, fields=LIMIT_FIELDS, instructions=instructions, sep=sep)


@router.post("/settings/price")
def save_price(price: str = Form(""), auth: Auth = Depends(csrf_protect)):
    def action():
        with sync_session() as s:
            SubscriptionService(s).set_price(auth.actor, price)
    return _guard(action, "/admin/settings", "Price updated. It applies to new requests.")


@router.post("/settings/limits")
def save_limits(auth: Auth = Depends(csrf_protect),
                activation_max_failed_attempts: str = Form(""), activation_attempt_window_minutes: str = Form(""),
                activation_code_expiry_hours: str = Form(""), payment_instructions: str = Form(""), separation: str = Form("")):
    raw = {"activation_max_failed_attempts": activation_max_failed_attempts,
           "activation_attempt_window_minutes": activation_attempt_window_minutes,
           "activation_code_expiry_hours": activation_code_expiry_hours}

    def action():
        if not auth.actor.can("settings.write"):
            raise ValidationFailure("You do not have permission to do that.")
        parsed = {}
        for key, label, lo, hi in LIMIT_FIELDS:
            value = raw[key].strip()
            if not value.isdigit() or not lo <= int(value) <= hi:
                raise ValidationFailure(f"{label}: enter a whole number from {lo} to {hi}.")
            parsed[key] = int(value)
        if len(payment_instructions) > 1000:
            raise ValidationFailure("Payment instructions are too long (1000 characters at most).")
        with sync_session() as s:
            cfg = SettingsService(s)
            for key, value in parsed.items():
                if cfg.get(key) != value:
                    cfg.set(key, value, auth.actor.id)
            if cfg.get("payment_instructions") != payment_instructions.strip():
                cfg.set("payment_instructions", payment_instructions.strip(), auth.actor.id)
            if auth.actor.is_super and bool(cfg.get("separation_of_duties")) != (separation == "on"):
                cfg.set("separation_of_duties", separation == "on", auth.actor.id)
    return _guard(action, "/admin/settings", "Settings saved.")


@router.get("/audit", response_class=HTMLResponse)
def audit_page(request: Request, auth: Auth = Depends(current)):
    if not auth.actor.can("audit.read"):
        raise HTTPException(status_code=403, detail="forbidden")
    with sync_session() as s:
        rows = queries.audit_rows(s)
    return render(request, "audit.html", auth, rows=rows)


@router.get("/account", response_class=HTMLResponse)
def account_page(request: Request, auth: Auth = Depends(current)):
    return render(request, "account.html", auth)


@router.post("/account/password")
def password(current_password: str = Form(""), new_password: str = Form(""), confirm_password: str = Form(""),
             auth: Auth = Depends(csrf_protect)):
    def action():
        with sync_session() as s:
            acct = s.scalar(select(AdminWebAccount).where(AdminWebAccount.username == auth.username).with_for_update())
            accounts.change_password(s, acct, current_password, new_password, confirm_password)
    response = _guard(action, "/admin/account", "Password changed. Please sign in again.")
    return response


# ------------------------------------------------------------------ live updates (polled by admin.js)
@router.get("/api/summary")
def api_summary(auth: Auth = Depends(api_current)):
    with sync_session() as s:
        stats = queries.summary(s)
        notes = [{"id": str(n.id), "kind": n.kind, "title": n.title, "unread": n.read_at is None, "at": months.format_expiry(n.created_at)}
                 for n in AdminNotificationService(s).recent(10)]
    stats["revenue_month"] = money.format_naira(stats.pop("revenue_month_kobo"))
    return JSONResponse({"stats": stats, "notifications": notes})


@router.post("/api/notifications/read")
def api_read(auth: Auth = Depends(api_current), csrf: str = Form("")):
    if not security.csrf_ok(_secret(), auth.session, csrf):
        raise HTTPException(status_code=403, detail="forbidden")
    with sync_session() as s:
        AdminNotificationService(s).mark_all_read()
    return JSONResponse({"ok": True})


@router.get("/fragments/{name}", response_class=HTMLResponse)
def fragment(request: Request, name: str, auth: Auth = Depends(api_current)):
    """Server-rendered pieces the page swaps in without a reload."""
    with sync_session() as s:
        if name == "requests":
            return render(request, "_requests.html", auth, rows=queries.open_requests(s), today=months.to_lagos(datetime.now(timezone.utc)).date().isoformat(),
                          sep=bool(SettingsService(s).get("separation_of_duties")))
        if name == "locked":
            active, _ = queries.lockouts(s)
            return render(request, "_locked.html", auth, active=active)
    raise HTTPException(status_code=404, detail="not found")
