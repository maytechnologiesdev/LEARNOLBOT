"""Level rules v1 (spec N4 item 7). Pure, stdlib only. Simple and safe:

* never change a level from one quiz (minimum two assessments, enforced even if a setting says less);
* sustained accuracy over several assessments at the CURRENT level before a promotion;
* no automatic demotion in v1: sustained decline only means 'reinforce'.
Every number is a setting; the rule version is stored with the evidence.
"""
from __future__ import annotations

from dataclasses import dataclass

RULE_VERSION = "v1.0"
HARD_MIN_ASSESSMENTS = 2


@dataclass(frozen=True)
class Assessment:
    level: int
    correct: int
    total: int

    @property
    def accuracy(self) -> float:
        return self.correct / self.total if self.total else 0.0


@dataclass(frozen=True)
class LevelRules:
    min_assessments: int = 3
    min_questions_each: int = 5
    min_accuracy: float = 0.85
    floor_accuracy: float = 0.70        # no single assessment in the window may be worse than this
    top_level: int = 5

    @classmethod
    def from_settings(cls, values: dict) -> "LevelRules":
        return cls(**{k: v for k, v in (values or {}).items() if k in cls.__dataclass_fields__})


@dataclass(frozen=True)
class Decision:
    action: str                      # promote | stay | reinforce
    reason: str
    evidence: dict


def evaluate(current_level: int, assessments_newest_first: list[Assessment], rules: LevelRules = LevelRules()) -> Decision:
    need = max(HARD_MIN_ASSESSMENTS, rules.min_assessments)
    window = [a for a in assessments_newest_first if a.level == current_level and a.total >= rules.min_questions_each][:need]
    evidence = {"rule_version": RULE_VERSION, "level": current_level, "need": need,
                "considered": [{"correct": a.correct, "total": a.total} for a in window]}
    if current_level >= rules.top_level:
        return Decision("stay", "already at the top level", evidence)
    if len(window) < need:
        return Decision("stay", f"needs {need} assessments at this level (has {len(window)})", evidence)
    total = sum(a.total for a in window)
    overall = sum(a.correct for a in window) / total
    evidence["overall_accuracy"] = round(overall, 3)
    if overall >= rules.min_accuracy and all(a.accuracy >= rules.floor_accuracy for a in window):
        return Decision("promote", "sustained accuracy across several assessments", evidence)
    if overall < 0.5:
        return Decision("reinforce", "accuracy is low; keep practising current-level words", evidence)
    return Decision("stay", "accuracy not yet high enough", evidence)


def next_level_eligible(recent_accuracy: float, assessments: int, revision_accuracy: float | None,
                        *, min_accuracy: float = 0.9, min_assessments: int = 3, min_revision: float = 0.8) -> bool:
    """Simple v1 threshold for the small share of next-level words (full logic arrives in L3)."""
    if assessments < max(HARD_MIN_ASSESSMENTS, min_assessments) or recent_accuracy < min_accuracy:
        return False
    return revision_accuracy is None or revision_accuracy >= min_revision
