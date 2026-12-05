"""Seeded placement question bank (Levels 1-5). Content, not logic.

OWNER REVIEW REQUIRED before launch: every question and its answer must be checked by a human, in
line with the v1 rule that all learner-facing content is human reviewed. Change BANK_VERSION whenever
a question is edited so level_history evidence stays interpretable.

Format: (id, level, prompt, (option, option, option, option), index_of_correct_option)
"""
from __future__ import annotations

from dataclasses import dataclass

BANK_VERSION = "placement-v1"


@dataclass(frozen=True)
class PlacementQuestion:
    id: str
    level: int
    prompt: str
    options: tuple[str, ...]
    answer: int


def _q(level: int, n: int, prompt: str, options: tuple[str, ...], answer: int) -> PlacementQuestion:
    return PlacementQuestion(f"L{level}-{n:02d}", level, prompt, options, answer)


_SYN = "Choose the word closest in meaning to “{}”."
_OPP = "Choose the word that means the opposite of “{}”."

BANK: tuple[PlacementQuestion, ...] = (
    # ---- Level 1: everyday words
    _q(1, 1, _SYN.format("big"), ("large", "small", "slow", "cold"), 0),
    _q(1, 2, _OPP.format("hot"), ("wet", "soft", "cold", "near"), 2),
    _q(1, 3, "She is very ___ because she did not sleep last night.", ("funny", "tired", "empty", "early"), 1),
    _q(1, 4, _SYN.format("begin"), ("finish", "stop", "start", "hide"), 2),
    _q(1, 5, "I use a ___ to cut paper.", ("pillow", "window", "scissors", "basket"), 2),
    _q(1, 6, _SYN.format("happy"), ("angry", "glad", "tired", "late"), 1),
    # ---- Level 2: common words
    _q(2, 1, _SYN.format("buy"), ("borrow", "forget", "purchase", "mend"), 2),
    _q(2, 2, _SYN.format("enormous"), ("tiny", "quiet", "ancient", "huge"), 3),
    _q(2, 3, _OPP.format("ancient"), ("modern", "broken", "famous", "clean"), 0),
    _q(2, 4, "She was ___ when she heard that she had won the prize.", ("careful", "hungry", "delighted", "nearby"), 2),
    _q(2, 5, _SYN.format("repair"), ("break", "count", "wash", "fix"), 3),
    _q(2, 6, "Which word describes a person who always tells the truth?", ("lazy", "shy", "honest", "rude"), 2),
    # ---- Level 3: intermediate
    _q(3, 1, _SYN.format("reluctant"), ("eager", "unwilling", "tired", "ready"), 1),
    _q(3, 2, "The medicine will ___ the pain.", ("collect", "pretend", "relieve", "divide"), 2),
    _q(3, 3, _SYN.format("abundant"), ("rare", "hidden", "bitter", "plentiful"), 3),
    _q(3, 4, _OPP.format("generous"), ("selfish", "polite", "famous", "nervous"), 0),
    _q(3, 5, "The company decided to ___ its office to a bigger city.",
       ("appreciate", "imitate", "relocate", "hesitate"), 2),
    _q(3, 6, "Which word means “to pause because you are not sure”?",
       ("celebrate", "estimate", "operate", "hesitate"), 3),
    # ---- Level 4: upper intermediate
    _q(4, 1, _SYN.format("inevitable"), ("unlikely", "impressive", "unavoidable", "temporary"), 2),
    _q(4, 2, _SYN.format("meticulous"), ("hasty", "precise", "ordinary", "fragile"), 1),
    _q(4, 3, _SYN.format("scarce"), ("plentiful", "visible", "ordinary", "rare"), 3),
    _q(4, 4, "Several documents ___ her claim, so nobody doubted her any more.",
       ("abandoned", "exaggerated", "substantiated", "interrupted"), 2),
    _q(4, 5, _SYN.format("ambiguous"), ("obvious", "unclear", "rude", "hidden"), 1),
    _q(4, 6, _SYN.format("mitigate"), ("worsen", "ignore", "approve", "lessen"), 3),
    _q(4, 7, _SYN.format("obsolete"), ("valuable", "hidden", "outdated", "complicated"), 2),
    # ---- Level 5: advanced
    _q(5, 1, _SYN.format("ubiquitous"), ("ancient", "harmless", "secretive", "omnipresent"), 3),
    _q(5, 2, _SYN.format("ephemeral"), ("eternal", "short-lived", "hostile", "delicate"), 1),
    _q(5, 3, _SYN.format("magnanimous"), ("boastful", "anxious", "generous", "thrifty"), 2),
    _q(5, 4, _SYN.format("capricious"), ("cautious", "cheerful", "loyal", "unpredictable"), 3),
    _q(5, 5, _SYN.format("exacerbate"), ("soothe", "explain", "delay", "worsen"), 3),
    _q(5, 6, _SYN.format("tenacious"), ("fragile", "persistent", "humorous", "careless"), 1),
)
