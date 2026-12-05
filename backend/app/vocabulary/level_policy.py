"""Level policy: the ONE place that decides what a learner of level L may see. Stdlib only.

Why this exists (owner requirement, phase N3):
  * Generation must not get stuck on simple English: higher levels MUST include longer, rarer words,
    all the way up to ABSOLUTE_MAX_WORD_LENGTH (31) letters at Level 5.
  * A beginner must never see an expert word: every learner-visible string (headword, synonyms,
    antonyms, related words, definitions, examples, notes) is checked against the word's level.

Length is a HARD ceiling per level (protects beginners, never a judgement call). The soft floor and
the length buckets steer the generator away from always producing short words. Frequency/difficulty
is a separate signal (difficulty.py); length alone never decides a level, but it can force one:
a 20-letter word cannot be Level 3.

All numbers below are DEFAULTS. Admins may tune the per-level maximum through the
`vocab_level_max_length` system setting (see profile_for), but never above 31 or below the
previous level's maximum (levels must stay nested).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

ABSOLUTE_MAX_WORD_LENGTH = 31
LEVELS: tuple[int, ...] = (1, 2, 3, 4, 5)
MIN_LEVEL, MAX_LEVEL = LEVELS[0], LEVELS[-1]

_LETTERS = re.compile(r"[^\W\d_]", re.UNICODE)
_TOKEN = re.compile(r"[A-Za-z][A-Za-z'’-]*")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def count_letters(word: str) -> int:
    """Letters only: hyphens, apostrophes and spaces are not counted ('well-known' = 9)."""
    return len(_LETTERS.findall(word))


@dataclass(frozen=True)
class LengthBucket:
    lo: int
    hi: int
    weight: float          # share of a generated batch that should land in this bucket

    def contains(self, n: int) -> bool:
        return self.lo <= n <= self.hi

    @property
    def label(self) -> str:
        return f"{self.lo}-{self.hi}"


@dataclass(frozen=True)
class LevelProfile:
    level: int
    name: str
    min_len: int                      # SOFT floor (generator steers to it; validators only warn)
    max_len: int                      # HARD ceiling for the headword and every learner-visible term
    max_sentence_words: int           # definitions / examples / notes
    text_token_max: int               # longest ordinary word allowed inside explanatory text
    allowed_long_tokens: int | None   # how many tokens above text_token_max a field may hold (None = any)
    zipf_low: float                   # frequency (Zipf scale) band that suggests this level
    zipf_high: float
    buckets: tuple[LengthBucket, ...]
    style: str                        # plain-language guidance placed into the generation prompt


def _b(lo: int, hi: int, w: float) -> LengthBucket:
    return LengthBucket(lo, hi, w)


DEFAULT_PROFILES: dict[int, LevelProfile] = {
    1: LevelProfile(1, "Beginner", 2, 7, 10, 8, 0, 5.2, 9.0,
                    (_b(2, 4, .35), _b(5, 5, .30), _b(6, 7, .35)),
                    "Everyday words a child or complete beginner knows. Very short, simple sentences."),
    2: LevelProfile(2, "Elementary", 4, 10, 14, 10, 0, 4.6, 5.2,
                    (_b(4, 6, .35), _b(7, 8, .40), _b(9, 10, .25)),
                    "Common words used in daily conversation. Short, clear sentences."),
    3: LevelProfile(3, "Intermediate", 5, 13, 18, 13, 1, 3.9, 4.6,
                    (_b(5, 7, .25), _b(8, 10, .40), _b(11, 13, .35)),
                    "Words from news, work and school. Clear sentences with some variety."),
    4: LevelProfile(4, "Upper-intermediate", 6, 17, 24, 17, 2, 3.2, 3.9,
                    (_b(6, 8, .25), _b(9, 12, .40), _b(13, 17, .35)),
                    "Formal, academic and professional vocabulary. Longer sentences are fine."),
    5: LevelProfile(5, "Advanced", 7, ABSOLUTE_MAX_WORD_LENGTH, 40, ABSOLUTE_MAX_WORD_LENGTH, None, 0.0, 3.2,
                    (_b(7, 9, .25), _b(10, 13, .30), _b(14, 19, .28), _b(20, ABSOLUTE_MAX_WORD_LENGTH, .17)),
                    "Rare, technical, literary and highly formal words, including very long ones "
                    "(up to 31 letters). Sophisticated sentences."),
}


def profile_for(level: int, max_len_overrides: dict | None = None) -> LevelProfile:
    """Profile for a level, applying optional admin overrides of the per-level maximum length.

    Overrides are sanitised: integers only, clamped to 1..31, kept non-decreasing across levels, and
    Level 5 always keeps the full 31 so the top level can never be capped by a typo.
    """
    if level not in DEFAULT_PROFILES:
        raise ValueError(f"level must be one of {LEVELS}, got {level!r}")
    base = DEFAULT_PROFILES[level]
    if not max_len_overrides:
        return base
    maxima = effective_max_lengths(max_len_overrides)
    new_max = maxima[level]
    if new_max == base.max_len:
        return base
    buckets = tuple(b for b in base.buckets if b.lo <= new_max)
    buckets = tuple(LengthBucket(b.lo, min(b.hi, new_max), b.weight) for b in buckets) or (_b(base.min_len, new_max, 1.0),)
    return LevelProfile(base.level, base.name, min(base.min_len, new_max), new_max, base.max_sentence_words,
                        max(base.text_token_max, new_max) if base.level == MAX_LEVEL else min(base.text_token_max, new_max + 1),
                        base.allowed_long_tokens, base.zipf_low, base.zipf_high, buckets, base.style)


def effective_max_lengths(overrides: dict | None = None) -> dict[int, int]:
    out: dict[int, int] = {}
    previous = 1
    for level in LEVELS:
        value = DEFAULT_PROFILES[level].max_len
        raw = (overrides or {}).get(str(level), (overrides or {}).get(level))
        if isinstance(raw, int) and not isinstance(raw, bool):
            value = raw
        value = max(previous, min(ABSOLUTE_MAX_WORD_LENGTH, value))
        out[level] = value
        previous = value
    out[MAX_LEVEL] = ABSOLUTE_MAX_WORD_LENGTH
    return out


def minimum_level_for_length(length: int, overrides: dict | None = None) -> int:
    """The lowest level whose ceiling admits a word of this length (a 20-letter word => Level 5)."""
    maxima = effective_max_lengths(overrides)
    for level in LEVELS:
        if length <= maxima[level]:
            return level
    return MAX_LEVEL


def word_fits_level(word: str, level: int, overrides: dict | None = None) -> bool:
    n = count_letters(word)
    return 1 <= n <= profile_for(level, overrides).max_len


# ---------------------------------------------------------------- what a LEARNER may see
def learner_ceiling(learner_level: int | None, content_cap_level: int) -> int:
    """Highest word level a learner may receive: never above their own level or their plan's cap.

    An un-placed learner (None) is treated as Level 1: safest default, never an expert word.
    """
    own = MIN_LEVEL if learner_level is None else max(MIN_LEVEL, min(MAX_LEVEL, learner_level))
    return min(own, max(MIN_LEVEL, min(MAX_LEVEL, content_cap_level)))


def visible_to_learner(word_level: int, word_length: int, learner_level: int | None, content_cap_level: int,
                       *, include_next_level: bool = False, overrides: dict | None = None) -> bool:
    """The single read-path rule N4's distribution engine must call (or mirror in SQL, see service.py).

    include_next_level lets N4 add its small, thresholded share of level+1 words, but even then the
    plan cap is respected and the word must still fit its own level's length ceiling.
    """
    ceiling = learner_ceiling(learner_level, content_cap_level)
    if include_next_level:
        ceiling = min(ceiling + 1, max(MIN_LEVEL, min(MAX_LEVEL, content_cap_level)))
    if not (MIN_LEVEL <= word_level <= ceiling):
        return False
    return word_length <= profile_for(word_level, overrides).max_len


def learner_max_word_length(learner_level: int | None, content_cap_level: int, overrides: dict | None = None) -> int:
    return profile_for(learner_ceiling(learner_level, content_cap_level), overrides).max_len


# ---------------------------------------------------------------- text complexity guard
def _headword_prefix(headword: str) -> str:
    h = re.sub(r"[^a-z]", "", headword.lower())
    return h[: max(4, len(h) - 3)] if h else ""


def check_text_for_level(text: str, level: int, headword: str = "", overrides: dict | None = None) -> list[str]:
    """Problems that would make `text` too hard for a learner of `level` (empty list = fine).

    The headword and its inflections are exempt (they are the thing being taught).
    """
    p = profile_for(level, overrides)
    issues: list[str] = []
    prefix = _headword_prefix(headword)
    long_tokens: list[str] = []
    for sentence in filter(None, (s.strip() for s in _SENTENCE_END.split(text.strip()))):
        tokens = _TOKEN.findall(sentence)
        if len(tokens) > p.max_sentence_words:
            issues.append(f"sentence has {len(tokens)} words (max {p.max_sentence_words} at Level {level})")
        for tok in tokens:
            norm = re.sub(r"[^a-z]", "", tok.lower())
            if prefix and norm.startswith(prefix):
                continue
            if len(norm) > p.text_token_max:
                long_tokens.append(tok)
    if p.allowed_long_tokens is not None and len(long_tokens) > p.allowed_long_tokens:
        issues.append(f"too-hard words for Level {level}: {', '.join(sorted(set(long_tokens))[:5])}")
    return issues
