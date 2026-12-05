"""Keyboards as plain data (no aiogram). `to_markup()` in handlers converts them for Telegram.

A Keyboard is a list of rows; a row is a list of Button(text, data). Tests check every data string
against the 64-byte callback limit without needing the framework.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import time

from app.users.validation import DELIVERY_TIME_PRESETS, TIMEZONE_CHOICES, daily_word_options, format_time
from bots.student_bot import callbacks as cb


@dataclass(frozen=True)
class Button:
    text: str
    data: str


Keyboard = list[list[Button]]


def _chunks(buttons: list[Button], per_row: int) -> Keyboard:
    return [buttons[i:i + per_row] for i in range(0, len(buttons), per_row)]


def placement_start() -> Keyboard:
    return [[Button("Start placement test", cb.build("pl", "go"))]]


def placement_question(number: int, option_count: int = 4) -> Keyboard:
    letters = "ABCD"[:option_count]
    row = [Button(letters[i], cb.build("pq", number, i)) for i in range(option_count)]
    return [row, [Button("I'm not sure", cb.build("pq", number, "x"))]]


def main_menu(show_coming_soon: bool = False) -> Keyboard:
    rows: Keyboard = [[Button("Today's words", cb.build("m", "words")), Button("Quiz", cb.build("qs", "q"))],
                      [Button("Revision", cb.build("qs", "r")), Button("Progress", cb.build("pr"))],
                      [Button("My level", cb.build("m", "level")), Button("Settings", cb.build("m", "settings"))],
                      [Button("Go Pro", cb.build("up", "go")), Button("Help", cb.build("m", "help"))]]
    return rows          # `show_coming_soon` is kept for compatibility; every listed feature is now built


def level(has_level: bool) -> Keyboard:
    top = [] if has_level else [[Button("Start placement test", cb.build("pl", "go"))]]
    return top + [[Button("Menu", cb.build("m", "menu"))]]


def settings_menu(reminders_enabled: bool) -> Keyboard:
    toggle = Button("Turn reminders off" if reminders_enabled else "Turn reminders on",
                    cb.build("s", "r", 0 if reminders_enabled else 1))
    return [[Button("Delivery time", cb.build("s", "t")), Button("Timezone", cb.build("s", "z"))],
            [Button("Daily words", cb.build("s", "n")), toggle],
            [Button("Menu", cb.build("m", "menu"))]]


def _mark(label: str, selected: bool) -> str:
    return f"✓ {label}" if selected else label


def delivery_time_picker(current: time) -> Keyboard:
    current_code = format_time(current).replace(":", "")
    buttons = [Button(_mark(f"{code[:2]}:{code[2:]}", code == current_code), cb.build("s", "t", code))
               for code in DELIVERY_TIME_PRESETS]
    return _chunks(buttons, 3) + [[Button("Back", cb.build("s", "home"))]]


def timezone_picker(current: str) -> Keyboard:
    buttons = [Button(_mark(label, iana == current), cb.build("s", "z", index))
               for index, (label, iana) in enumerate(TIMEZONE_CHOICES)]
    return _chunks(buttons, 2) + [[Button("Back", cb.build("s", "home"))]]


def daily_words_picker(current: int, limit: int) -> Keyboard:
    buttons = [Button(_mark(str(n), n == current), cb.build("s", "n", n)) for n in daily_word_options(limit)]
    return _chunks(buttons, 5) + [[Button("Back", cb.build("s", "home"))]]


def all_data(keyboard: Keyboard) -> list[str]:
    return [b.data for row in keyboard for b in row]
