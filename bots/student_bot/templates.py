"""Message templates. Pure functions returning HTML for parse_mode=HTML.

Rule: every dynamic value goes through escape_html(); the markup (<b>, <i>, <a>) is ours.
Terminology is fixed here so the whole bot speaks the same way:
  "level", "placement test", "daily words", "delivery time", "timezone", "reminders".
"""
from __future__ import annotations

from datetime import time

from app.core.messaging import escape_html as esc
from app.learning_engine.placement_flow import PlacementPrompt
from app.users.validation import format_time, timezone_label

BOT_NAME = "MAY LEARNOL"
LETTERS = "ABCD"


NEED_START = "Please send /start to begin."
NOT_READY_HINT = "Please finish setting up first: send /start."
UNKNOWN_INPUT = "I didn't understand that. Use the buttons below, or send /help to see what I can do."
OWNER_BOUND = ("<b>You are the owner of this bot.</b>\nYour Telegram account is now the owner for good: only this account, not the username, decides from now on. "
               "Send /admin to open the admin menu. Learners never see it.")
MAINTENANCE = f"{BOT_NAME} is being updated right now. Please try again in a little while."
SOON = "This feature is coming soon."
PLACEMENT_EXPIRED = "That placement session has expired. Send /start to begin again."


def suspended_text(support_contact: str = "") -> str:
    base = "Your account is currently suspended, so I can't continue right now."
    return f"{base} Please contact {esc(support_contact)}." if support_contact else base


def placement_intro() -> str:
    return (f"<b>Welcome to {BOT_NAME}</b>\n\n"
            "I help you grow your vocabulary with a few new words every day, quizzes and revision.\n\n"
            "Let's find your starting <b>level</b>. The placement test has 10 quick vocabulary questions "
            "and takes about two minutes. If you're not sure, tap <i>I'm not sure</i>, so I can place you accurately.\n\n"
            "Ready?")


def placement_question(prompt: PlacementPrompt) -> str:
    options = "\n".join(f"<b>{LETTERS[i]}.</b> {esc(opt)}" for i, opt in enumerate(prompt.options))
    return f"<b>Question {prompt.number} of {prompt.total}</b>\n\n{esc(prompt.question)}\n\n{options}"


def placement_result(level: int, settings_line: str) -> str:
    return (f"<b>Your starting level: Level {level}</b>\n\n"
            "This level is <i>provisional</i>. I will confirm it as you learn and I see more of your answers.\n\n"
            f"{settings_line}\n\nChange these any time with /settings.")


def settings_line(delivery: time, tz: str, daily_words: int, reminders: bool) -> str:
    return (f"Your daily words: <b>{daily_words}</b>, delivered at <b>{format_time(delivery)}</b> "
            f"({esc(timezone_label(tz))}). Reminders: <b>{'on' if reminders else 'off'}</b>.")


def main_menu(first_time: bool = False) -> str:
    return "What would you like to do?" if first_time else f"<b>{BOT_NAME}</b>\n\nWhat would you like to do?"


def welcome_back(level: int, provisional: bool) -> str:
    note = " (provisional)" if provisional else ""
    return f"<b>Welcome back!</b> You are on <b>Level {level}</b>{note}.\n\nWhat would you like to do?"


def level_text(level: int | None, provisional: bool) -> str:
    if level is None:
        return "You don't have a level yet. Take the placement test and I'll find it for you."
    status = ("This level is <i>provisional</i>; it will be confirmed as you learn." if provisional
              else "This level has been confirmed.")
    return f"<b>Your level: Level {level}</b>\n\n{status}"


def help_text() -> str:
    return (f"<b>{BOT_NAME} help</b>\n\n"
            "/start: set up your account or return to the menu\n"
            "/word: today's words\n"
            "/quiz: a short quiz on your words\n"
            "/revision: review words that are due\n"
            "/progress: streak, words learned and your level progress\n"
            "/sentence: write a sentence and get AI feedback\n"
            "/explain: a deeper explanation for Advanced and Expert words\n"
            "/upgrade: get Pro\n"
            "/activate: enter your activation code\n"
            "/level: see your level\n"
            "/privacy and /terms: how your data is used, and the rules\n"
            "/settings: change your delivery time, timezone, daily words and reminders\n"
            "/help: show this message")


def settings_summary(delivery: time, tz: str, daily_words: int, reminders: bool) -> str:
    return ("<b>Settings</b>\n\n"
            f"Delivery time: <b>{format_time(delivery)}</b>\n"
            f"Timezone: <b>{esc(timezone_label(tz))}</b>\n"
            f"Daily words: <b>{daily_words}</b>\n"
            f"Reminders: <b>{'on' if reminders else 'off'}</b>")


def pick_delivery_time(current: time) -> str:
    return f"<b>Delivery time</b>\n\nCurrently {format_time(current)}. When should I send your daily words?"


def pick_timezone(current: str) -> str:
    return f"<b>Timezone</b>\n\nCurrently {esc(timezone_label(current))}. Which timezone are you in?"


def pick_daily_words(current: int, limit: int) -> str:
    return (f"<b>Daily words</b>\n\nCurrently {current}. How many new words per day? "
            f"Your plan allows up to {limit}.")
