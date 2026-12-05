"""Distribution engine v1 (spec N4 item 1): simple, deterministic given an RNG. Pure, stdlib only.

The service hands in already-filtered candidates (published, level-appropriate, within the entitlement cap).
This module only decides WHICH ones, honouring: no repeats, topic diversity, the next-level share and a
low-inventory fallback that never reaches for a level the learner should not see.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Candidate:
    word_id: str
    level: int
    topic: str | None


@dataclass
class PickResult:
    picked: list[Candidate] = field(default_factory=list)
    shortage: int = 0                  # words we could not find at all -> alert admin
    relaxed_diversity: bool = False    # had to break the topic rule (neighbouring-topic fallback)


def pick_words(candidates: list[Candidate], *, count: int, already: set[str], recent_topics: list[str | None],
               max_consecutive: int = 2, rng: random.Random | None = None) -> PickResult:
    """Pick up to `count` new words. `recent_topics` is the topic order of the learner's latest deliveries."""
    rng = rng or random.Random()
    pool = [c for c in candidates if c.word_id not in already]
    # De-duplicate defensively (a word must never appear twice in one batch).
    seen: set[str] = set()
    pool = [c for c in pool if not (c.word_id in seen or seen.add(c.word_id))]
    rng.shuffle(pool)
    result = PickResult()
    tail = list(recent_topics)

    def run_length(topic) -> int:
        n = 0
        for t in reversed(tail):
            if t == topic and topic is not None:
                n += 1
            else:
                break
        return n

    while len(result.picked) < count and pool:
        choice = next((c for c in pool if run_length(c.topic) < max_consecutive), None)
        if choice is None:                      # only over-used topics remain: relax rather than send nothing
            choice = pool[0]
            result.relaxed_diversity = True
        pool.remove(choice)
        result.picked.append(choice)
        tail.append(choice.topic)
    result.shortage = count - len(result.picked)
    return result


def level_mix(count: int, level: int, *, next_level_share: float, eligible: bool, cap_level: int) -> dict[int, int]:
    """How many words to take from each level. The next level is used ONLY when the learner is eligible and the
    entitlement cap allows it; the share is a setting. Always returns at least the learner's own level."""
    nxt = level + 1
    extra = 0
    if eligible and nxt <= cap_level and next_level_share > 0 and count >= 2:
        extra = min(count - 1, max(1, int(count * next_level_share)))
    mix = {level: count - extra}
    if extra:
        mix[nxt] = extra
    return mix


def effective_level(level: int, cap_level: int) -> int:
    """Entitlement never changes a learner's level, it only caps the content they receive."""
    return max(1, min(level, cap_level))
