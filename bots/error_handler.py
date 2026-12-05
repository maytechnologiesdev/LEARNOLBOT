"""aiogram error handler (adapter layer). Handlers hold no business logic; this just maps errors.

Users only ever receive `to_user_message(exc)`. The real error is audited (incident + event) together with WHO was
affected, WHAT they were doing and the friendly message they saw, so the admin audit view can answer "what happened".

aiogram is imported lazily so the module can be imported without it (e.g. in tests).
"""
from __future__ import annotations

from app.core.errors import to_user_message
from app.incidents.context import bot_error_context
from app.incidents.service import IncidentService


def _parts(update):
    """(message, callback, from_user, kind) for any update shape."""
    callback = getattr(update, "callback_query", None)
    message = getattr(update, "message", None) or getattr(callback, "message", None)
    from_user = getattr(getattr(update, "message", None), "from_user", None) or getattr(callback, "from_user", None)
    kind = "callback_query" if callback is not None else "message" if getattr(update, "message", None) is not None else "update"
    return message, callback, from_user, kind


async def on_error(event, *, service: str = "bot") -> bool:
    """Register with: dp.errors.register(on_error). `event` is aiogram's ErrorEvent."""
    exc = event.exception
    update = event.update
    message, callback, from_user, kind = _parts(update)
    friendly = to_user_message(exc)
    text = getattr(getattr(update, "message", None), "text", None)
    context = bot_error_context(service=service, telegram_id=getattr(from_user, "id", None), text=text,
                                callback_data=getattr(callback, "data", None), update_kind=kind, user_message=friendly)
    await IncidentService.record_async(exc, context)
    if callback is not None:
        try:
            await callback.answer()   # stop the button's loading spinner
        except Exception:  # noqa: BLE001
            pass
    chat_id = getattr(from_user, "id", None)
    if message is not None and chat_id is not None:
        try:
            await message.answer(friendly)
        except Exception:  # blocked/unreachable users are a normal state, not an incident
            pass
    return True
