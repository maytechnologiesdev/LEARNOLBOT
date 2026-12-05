from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.errors import register_error_handlers
from app.api.middleware import CorrelationIdMiddleware, SecurityHeadersMiddleware
from app.api.routes import admin_errors, health, internal, telegram
from app.bootstrap import bootstrap
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level, persist_warnings=settings.persist_warning_logs)
    log = get_logger("startup")
    try:
        await asyncio.to_thread(bootstrap)
    except Exception:  # noqa: BLE001  a failed seed must be visible but should not stop /health
        log.exception("bootstrap_failed")
    try:                                          # Phase 0: resume interrupted jobs, undo locks left without a session
        from app.cm.gateway import AiogramGateway
        from app.cm.startup import run_startup_recovery

        gateway = None
        if settings.telegram_student_bot_token:
            from bots.student_bot.dispatcher import get_student_runtime
            gateway = AiogramGateway(get_student_runtime().bot)
        log.info("cm_startup_recovery", extra=await run_startup_recovery(gateway))
    except Exception:  # noqa: BLE001  recovery must be visible but must not stop /health
        log.exception("cm_startup_recovery_failed")
    if settings.is_production:
        for name in ("telegram_student_bot_token", "telegram_student_webhook_secret"):
            if not getattr(settings, name):
                log.error("student_bot_misconfigured", extra={"missing": name})
        if not (settings.super_admin_telegram_id or settings.owner_telegram_username):
            log.error("owner_not_configured", extra={"missing": "OWNER_TELEGRAM_USERNAME or SUPER_ADMIN_TELEGRAM_ID"})     # nobody could use the admin menu (fails closed)
        for name in ("activation_code_pepper", "internal_signing_secret", "admin_web_session_secret"):
            if getattr(settings, name) in ("", "change-me"):
                log.error("secret_not_set", extra={"missing": name})
    yield
    try:
        from bots.student_bot.dispatcher import shutdown_student_runtime

        await shutdown_student_runtime()
    except Exception:  # noqa: BLE001  shutdown must never raise
        log.warning("student_runtime_shutdown_failed")


def create_app() -> FastAPI:
    app = FastAPI(title="MAY LEARNOL API", version="1.2.0-n5", lifespan=lifespan,
                  docs_url=None if get_settings().is_production else "/docs", redoc_url=None)
    app.add_middleware(SecurityHeadersMiddleware, production=get_settings().is_production)
    app.add_middleware(CorrelationIdMiddleware)
    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(internal.router)
    app.include_router(admin_errors.router)
    app.include_router(telegram.router)
    from app.admin_web.router import mount as mount_admin_web
    mount_admin_web(app)                      # N5: the dynamic admin website at /admin
    if not get_settings().is_production:
        @app.get("/debug/raise", include_in_schema=False)
        async def debug_raise():  # proves the error pipeline end to end
            raise RuntimeError("forced api failure password=hunter2")
    return app


app = create_app()
