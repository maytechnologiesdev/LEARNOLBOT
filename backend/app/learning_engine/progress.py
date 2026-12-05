"""Streaks and achievements. Pure, stdlib only."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta


def update_streak(last_active: date | None, streak: int, longest: int, today: date) -> tuple[int, int]:
    """Count a day of activity. Same day: unchanged. Next day: +1. Gap: restart at 1."""
    if last_active == today:
        return streak, longest
    new = streak + 1 if last_active == today - timedelta(days=1) else 1
    return new, max(longest, new)


@dataclass(frozen=True)
class Stats:
    words_learned: int = 0
    words_mastered: int = 0
    quizzes_done: int = 0
    streak: int = 0
    perfect_quiz: bool = False


ACHIEVEMENTS: dict[str, tuple[str, str]] = {
    "first_word": ("First word", "You learned your first word."),
    "ten_words": ("10 words", "10 words learned."),
    "fifty_words": ("50 words", "50 words learned."),
    "first_quiz": ("First quiz", "You finished a quiz."),
    "perfect_quiz": ("Perfect score", "A quiz with every answer right."),
    "streak_3": ("3-day streak", "Three days in a row."),
    "streak_7": ("7-day streak", "A full week in a row."),
    "first_mastered": ("First mastered word", "A word you now know well."),
}


def newly_earned(stats: Stats, have: set[str]) -> list[str]:
    rules = {
        "first_word": stats.words_learned >= 1, "ten_words": stats.words_learned >= 10,
        "fifty_words": stats.words_learned >= 50, "first_quiz": stats.quizzes_done >= 1,
        "perfect_quiz": stats.perfect_quiz, "streak_3": stats.streak >= 3, "streak_7": stats.streak >= 7,
        "first_mastered": stats.words_mastered >= 1,
    }
    return [code for code, ok in rules.items() if ok and code not in have]


def promotion_progress(assessments_at_level: int, needed: int) -> int:
    """Percent progress toward the assessments needed for a promotion proposal."""
    return 0 if needed <= 0 else min(100, int(100 * assessments_at_level / needed))
