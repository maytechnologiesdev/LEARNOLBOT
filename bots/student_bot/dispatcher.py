"""Builds the Bot, Dispatcher and TelegramSender once per process (stateless handlers, A3)."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from app.core.config import get_settings
from app.core.errors import FatalError
from app.core.kv import get_kv
from app.core.ratelimit import SendRateLimiter
from app.database.session import async_session_factory
from app.users.service import UserService
from bots.admin_bot.billing_handlers import billing_router
from bots.admin_bot.handlers import router as admin_vocab_router
from bots.admin_bot.ops_handlers import ops_router
from bots.error_handler import on_error
from bots.student_bot.admin_access import guard
from bots.student_bot.channel_admin_handlers import channel_admin_router
from bots.student_bot.group_handlers import group_router
from bots.student_bot.poll_handlers import poll_router
from bots.student_bot.handlers import router
from bots.student_bot.assignment_handlers import assignment_router
from bots.student_bot.test_handlers import test_router
from bots.student_bot.report_handlers import report_router
from bots.student_bot.learning_handlers import learning_router
from bots.student_bot.legal_handlers import legal_router
from bots.student_bot.upgrade_handlers import upgrade_router
from bots.student_bot.middleware import StudentContextMiddleware
from bots.telegram_sender import TelegramSender

ALLOWED_UPDATES = ["message", "callback_query", "my_chat_member", "poll_answer"]   # my_chat_member (Phase 2): the bot added, promoted or removed; poll_answer (Phase 3): a learner's answer to a quiz poll
COMMANDS = [("start", "Set up or open the menu"), ("word", "Today's words"), ("quiz", "Short quiz"),
            ("revision", "Review due words"), ("progress", "Your progress"), ("sentence", "Sentence feedback (AI)"),
            ("explain", "Deeper explanation (AI)"), ("upgrade", "Get Pro"), ("activate", "Enter an activation code"), ("level", "See your level"),
            ("settings", "Delivery time, timezone and reminders"), ("report", "Your last 30 days"), ("deletemydata", "Delete my learning data"), ("privacy", "How your data is used"),
            ("terms", "Terms of use"), ("help", "How to use the bot")]


@dataclass
class StudentRuntime:
    bot: Bot
    dispatcher: Dispatcher
    sender: TelegramSender


async def _mark_unreachable(chat_id: int) -> None:
    async with async_session_factory()() as session:     # own session: never tangled with the handler's transaction
        await UserService(session).mark_unreachable(chat_id)
        await session.commit()


def build_runtime(token: str | None = None) -> StudentRuntime:
    token = token or get_settings().telegram_student_bot_token
    if not token:
        raise FatalError("TELEGRAM_STUDENT_BOT_TOKEN is not configured")
    bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    sender = TelegramSender(bot, SendRateLimiter(get_kv()), on_unreachable=_mark_unreachable)
    dispatcher = Dispatcher(sender=sender)               # `sender` becomes available to every handler
    dispatcher.errors.register(on_error)
    middleware = StudentContextMiddleware()
    dispatcher.message.outer_middleware(middleware)
    dispatcher.callback_query.outer_middleware(middleware)
    dispatcher.include_router(group_router)           # Phase 2: my_chat_member only (the learner middleware does not wrap it)
    dispatcher.include_router(poll_router)            # Phase 3: poll_answer only, like group_router no learner middleware is involved
    dispatcher.include_router(channel_admin_router)   # admin-only /channel; answers False for everyone else, so nothing changes for learners
    guard(billing_router, ops_router, admin_vocab_router)      # one bot: the admin routers answer administrators doing administration, and nobody else
    dispatcher.include_router(billing_router)          # N5/N6 admin commands (payments, codes). Learners never match: see admin_access.IsAdminUpdate
    dispatcher.include_router(ops_router)              # before admin_vocab_router: its text handler must stay last of the admin routers
    dispatcher.include_router(admin_vocab_router)
    dispatcher.include_router(legal_router)
    dispatcher.include_router(upgrade_router)    # before `router` (catch-all fallback stays last)
    dispatcher.include_router(learning_router)   # before `router`: its catch-all fallback must stay last
    dispatcher.include_router(report_router)       # Phase 8: /report and /deletemydata (private chat only); before `router` so its fallback stays last
    dispatcher.include_router(test_router)         # Phase 7: /start tst_<id> and the timed answers; before assignment_router so a test in progress takes the typed answer
    dispatcher.include_router(assignment_router)   # Phase 5: /start asg_<id> and the answers; after learning_router so an explicit sentence prompt wins, before `router` so its /start does not
    dispatcher.include_router(router)
    return StudentRuntime(bot, dispatcher, sender)


@lru_cache
def get_student_runtime() -> StudentRuntime:
    return build_runtime()


async def shutdown_student_runtime() -> None:
    if get_student_runtime.cache_info().currsize:
        await get_student_runtime().bot.session.close()
        get_student_runtime.cache_clear()
