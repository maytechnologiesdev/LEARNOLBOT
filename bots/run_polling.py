"""LOCAL DEVELOPMENT ONLY: long polling (A2 forbids it anywhere else).

    cd backend && PYTHONPATH=..:. python -m bots.run_polling
"""
from __future__ import annotations

import asyncio

from app.core.config import get_settings
from bots.student_bot.dispatcher import ALLOWED_UPDATES, build_runtime


async def main() -> None:
    if get_settings().app_env != "development":
        raise SystemExit("Polling is for developer laptops only. Use the webhook.")
    runtime = build_runtime()
    await runtime.bot.delete_webhook()
    await runtime.dispatcher.start_polling(runtime.bot, allowed_updates=ALLOWED_UPDATES)


if __name__ == "__main__":
    asyncio.run(main())
