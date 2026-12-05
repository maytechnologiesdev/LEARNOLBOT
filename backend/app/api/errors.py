"""FastAPI exception handlers: record incident, return a friendly message + correlation ID."""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.correlation import HEADER_NAME, get_correlation_id
from app.core.errors import GENERIC_MESSAGE, LearnolError, RetryableError, UserFacingError, to_user_message
from app.core.logging import get_logger
from app.incidents.context import api_error_context
from app.incidents.service import IncidentService, should_record

log = get_logger("api")


def _cid(request: Request) -> str | None:
    return get_correlation_id() or request.scope.get("correlation_id")


def _response(status: int, message: str, cid: str | None) -> JSONResponse:
    headers = {HEADER_NAME: cid} if cid else {}
    return JSONResponse({"message": message, "correlation_id": cid}, status_code=status, headers=headers)


async def learnol_error_handler(request: Request, exc: LearnolError) -> JSONResponse:
    cid = _cid(request)
    if should_record(exc):
        await IncidentService.record_async(exc, api_error_context(method=request.method, path=request.url.path,
                                                                    user_message=to_user_message(exc)))
        log.error("api_error", extra={"error_type": type(exc).__name__})
    status = 400 if isinstance(exc, UserFacingError) else 503 if isinstance(exc, RetryableError) else 500
    return _response(status, to_user_message(exc), cid)


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    cid = _cid(request)
    await IncidentService.record_async(exc, api_error_context(method=request.method, path=request.url.path,
                                                                user_message=GENERIC_MESSAGE))
    log.error("api_unhandled", extra={"error_type": type(exc).__name__}, exc_info=exc)
    return _response(500, GENERIC_MESSAGE, cid)


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(LearnolError, learnol_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)
