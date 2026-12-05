"""Adaptive placement engine. PURE: no I/O, no framework imports, fully deterministic given a seed.

Design (spec N2 item 4):
  * about 10 questions drawn from the seeded bank across Levels 1-5
  * a simple staircase: start at Level 3, move up one level after a correct answer, down one after a
    wrong (or "not sure") answer, clamped to 1..5
  * the result is the HIGHEST level L where the learner scored at least 50% at L itself AND at least 50%
    over everything asked at or below L (so one lucky guess cannot lift a weak learner). The result is
    always PROVISIONAL here; later assessments (phase N4) are what confirm it.
"""
from __future__ import annotations

import random
from dataclasses import asdict, dataclass, field
from typing import Any

from app.learning_engine.placement_bank import BANK, BANK_VERSION, PlacementQuestion

MIN_LEVEL = 1
MAX_LEVEL = 5
START_LEVEL = 3
QUESTION_COUNT = 10
PASS_ACCURACY = 0.5
NOT_SURE = -1   # a learner who taps "I'm not sure" is scored as wrong (discourages blind guessing)


@dataclass
class AnswerRecord:
    qid: str
    level: int
    correct: bool


@dataclass
class PlacementState:
    """Everything needed to continue a placement from another process. JSON-serialisable."""
    seed: int
    answers: list[AnswerRecord] = field(default_factory=list)
    current_qid: str | None = None
    current_order: list[int] = field(default_factory=list)   # displayed option order (indexes into q.options)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlacementState":
        return cls(seed=int(data["seed"]),
                   answers=[AnswerRecord(**a) for a in data.get("answers", [])],
                   current_qid=data.get("current_qid"),
                   current_order=list(data.get("current_order", [])))


@dataclass(frozen=True)
class PlacementResult:
    level: int
    provisional: bool
    accuracy_by_level: dict[int, float]
    evidence: dict[str, Any]


_BY_ID = {q.id: q for q in BANK}


def question_by_id(qid: str, bank: tuple[PlacementQuestion, ...] = BANK) -> PlacementQuestion:
    if bank is BANK:
        return _BY_ID[qid]
    return next(q for q in bank if q.id == qid)


def target_level(answers: list[AnswerRecord]) -> int:
    """Level of the NEXT question, from the previous answer (staircase)."""
    if not answers:
        return START_LEVEL
    last = answers[-1]
    step = 1 if last.correct else -1
    return max(MIN_LEVEL, min(MAX_LEVEL, last.level + step))


def pick_question(bank: tuple[PlacementQuestion, ...], level: int, asked: set[str],
                  rng: random.Random) -> PlacementQuestion:
    """A not-yet-asked question at `level`; if that level is used up, the nearest level that is not."""
    for distance in range(0, MAX_LEVEL):
        for lv in ((level - distance, level + distance) if distance else (level,)):
            pool = [q for q in bank if q.level == lv and q.id not in asked]
            if pool:
                return rng.choice(pool)
    raise ValueError("placement bank exhausted")


def advance(state: PlacementState, bank: tuple[PlacementQuestion, ...] = BANK) -> PlacementQuestion | None:
    """Select the next question and store it in `state`. Returns None when the placement is complete."""
    if len(state.answers) >= QUESTION_COUNT:
        state.current_qid, state.current_order = None, []
        return None
    rng = random.Random(f"{state.seed}:{len(state.answers)}")
    q = pick_question(bank, target_level(state.answers), {a.qid for a in state.answers}, rng)
    order = list(range(len(q.options)))
    rng.shuffle(order)
    state.current_qid, state.current_order = q.id, order
    return q


def record_answer(state: PlacementState, choice: int,
                  bank: tuple[PlacementQuestion, ...] = BANK) -> AnswerRecord:
    """Score `choice` (a DISPLAYED position 0..3, or NOT_SURE) against the current question."""
    if state.current_qid is None:
        raise ValueError("no current question")
    q = question_by_id(state.current_qid, bank)
    if choice == NOT_SURE:
        correct = False
    elif 0 <= choice < len(state.current_order):
        correct = state.current_order[choice] == q.answer
    else:
        raise ValueError("choice out of range")
    record = AnswerRecord(q.id, q.level, correct)
    state.answers.append(record)
    state.current_qid, state.current_order = None, []
    return record


def compute_result(answers: list[AnswerRecord]) -> PlacementResult:
    per_level: dict[int, list[bool]] = {}
    for a in answers:
        per_level.setdefault(a.level, []).append(a.correct)
    accuracy = {lv: sum(v) / len(v) for lv, v in sorted(per_level.items())}
    passed = []
    for lv, acc in accuracy.items():
        at_or_below = [a.correct for a in answers if a.level <= lv]
        if acc >= PASS_ACCURACY and sum(at_or_below) / len(at_or_below) >= PASS_ACCURACY:
            passed.append(lv)
    level = max(passed) if passed else MIN_LEVEL
    evidence = {
        "bank_version": BANK_VERSION,
        "questions": [{"id": a.qid, "level": a.level, "correct": a.correct} for a in answers],
        "accuracy_by_level": {str(lv): round(acc, 2) for lv, acc in accuracy.items()},
        "method": "staircase-start3-highest-level-50pct-cumulative",
    }
    return PlacementResult(level=level, provisional=True, accuracy_by_level=accuracy, evidence=evidence)
