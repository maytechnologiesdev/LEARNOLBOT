"""First-version difficulty classification: word frequency + the admin's chosen level (no AI; AI is L2).

The admin's level is authoritative, with two guard rails:
  * length forces a MINIMUM level (a 20-letter word cannot be Level 3), enforced as an error in validators;
  * a big mismatch with word frequency is a WARNING for the reviewer.
Frequency uses the Zipf scale (about 1 = very rare ... 7+ = 'the'). `wordfreq` is optional; without it the
classifier still works from length alone and says so.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from app.vocabulary.level_policy import DEFAULT_PROFILES, LEVELS, count_letters, minimum_level_for_length


class FrequencyProvider(Protocol):
    def zipf(self, word: str) -> float | None: ...


class WordfreqProvider:
    """Uses the optional `wordfreq` package. Returns None for unknown words (very rare or invalid)."""

    def __init__(self, lang: str = "en"):
        from wordfreq import zipf_frequency  # imported lazily: optional dependency
        self._fn, self._lang = zipf_frequency, lang

    def zipf(self, word: str) -> float | None:
        value = self._fn(word.lower(), self._lang)
        return float(value) if value and value > 0 else None


def get_frequency_provider() -> FrequencyProvider | None:
    try:
        return WordfreqProvider()
    except Exception:  # noqa: BLE001 - optional dependency missing is normal
        return None


@dataclass(frozen=True)
class Difficulty:
    suggested_level: int
    score: float                 # 0 (very easy) .. 1 (very hard)
    zipf: float | None
    warning: str | None = None


def level_from_zipf(zipf: float) -> int:
    for level in LEVELS:
        p = DEFAULT_PROFILES[level]
        if p.zipf_low <= zipf < p.zipf_high or (level == 1 and zipf >= p.zipf_high):
            return level
    return LEVELS[-1]


def classify(word: str, admin_level: int, freq: FrequencyProvider | None = None,
             length_overrides: dict | None = None) -> Difficulty:
    n = count_letters(word)
    length_floor = minimum_level_for_length(n, length_overrides)
    z = freq.zipf(word) if freq is not None else None
    if z is None:
        suggested = max(length_floor, admin_level)
        score = round(min(1.0, n / 31), 3)
        return Difficulty(suggested, score, None)
    suggested = max(level_from_zipf(z), length_floor)
    score = round(max(0.0, min(1.0, 1 - z / 8)), 3)
    warning = None
    if abs(suggested - admin_level) >= 2:
        warning = f"word frequency suggests Level {suggested}, but Level {admin_level} was chosen"
    return Difficulty(suggested, score, round(z, 2), warning)
