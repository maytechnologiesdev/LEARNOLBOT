"""Register (or remove) the bot's webhook and its command list. There is ONE bot (learners, channel, group and administrators).

    cd backend && PYTHONPATH=..:. python -m bots.set_webhook          # set
    cd backend && PYTHONPATH=..:. python -m bots.set_webhook --delete # remove
"""
from __future__ import annotations

import asyncio
import sys

from aiogram import Bot
from aiogram.types import BotCommand

from app.core.config import get_settings
from bots.student_bot.dispatcher import ALLOWED_UPDATES, COMMANDS


async def main(delete: bool) -> None:
    s = get_settings()
    bot = Bot(token=s.telegram_student_bot_token)
    try:
        if delete:
            await bot.delete_webhook()
            print("webhook removed")
            return
        if not (s.public_base_url.startswith("https://") and s.telegram_student_webhook_secret):
            raise SystemExit("Set PUBLIC_BASE_URL (https) and TELEGRAM_STUDENT_WEBHOOK_SECRET first.")
        await bot.set_webhook(f"{s.public_base_url.rstrip('/')}/telegram/student/webhook",
                              secret_token=s.telegram_student_webhook_secret, allowed_updates=ALLOWED_UPDATES)
        await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in COMMANDS])
        print("webhook and commands set")
    finally:
        await bot.session.close()


async def retire_admin_webhook() -> None:
    """One-off, for an installation that used to have a second (admin) bot: remove that bot's webhook so it stops calling a route that no longer exists.
    Needs the old TELEGRAM_ADMIN_BOT_TOKEN. Afterwards revoke that token in BotFather and delete it from .env."""
    s = get_settings()
    if not s.telegram_admin_bot_token:
        raise SystemExit("No TELEGRAM_ADMIN_BOT_TOKEN set: nothing to retire.")
    bot = Bot(token=s.telegram_admin_bot_token)
    try:
        await bot.delete_webhook()
        print("the old admin bot's webhook was removed; now revoke its token in BotFather and delete TELEGRAM_ADMIN_BOT_TOKEN from .env")
    finally:
        await bot.session.close()


if __name__ == "__main__":
    # `--retire-admin` removes the webhook of the old second bot (see above); the default registers THE bot.
    asyncio.run(retire_admin_webhook() if "--retire-admin" in sys.argv else main("--delete" in sys.argv))
