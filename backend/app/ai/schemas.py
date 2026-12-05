"""Strict validation of AI output (spec L4 tests: structured scores validated, malformed output retried in bounds).

Pure, stdlib only. The model's text is untrusted data: nothing here executes it or lets it trigger actions.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from app.learning_engine.quiz_builder import validate_question_dict

SCORE_FIELDS = ("meaning", "grammar", "context", "structure", "naturalness")
MAX_FEEDBACK = 400


class AIOutputError(Exception):
    """The model replied, but not in the required shape."""


def extract_json_object(raw: str) -> dict:
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise AIOutputError("no JSON object in the reply")
    try:
        data = json.loads(text[start:end + 1])
    except ValueError as exc:
        raise AIOutputError("reply was not valid JSON") from exc
    if not isinstance(data, dict):
        raise AIOutputError("reply was not a JSON object")
    return data


def _score(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise AIOutputError("a score was not a whole number")
    n = int(value)
    if not 0 <= n <= 10:
        raise AIOutputError("a score was outside 0-10")
    return n


@dataclass(frozen=True)
class SentenceScores:
    meaning: int
    grammar: int
    context: int
    structure: int
    naturalness: int
    feedback: str

    @property
    def overall(self) -> float:
        return round(sum(getattr(self, f) for f in SCORE_FIELDS) / len(SCORE_FIELDS), 1)

    def as_dict(self) -> dict:
        return {**{f: getattr(self, f) for f in SCORE_FIELDS}, "feedback": self.feedback, "overall": self.overall}


def parse_sentence_scores(raw: str) -> SentenceScores:
    data = extract_json_object(raw)
    scores = {f: _score(data.get(f)) for f in SCORE_FIELDS}
    feedback = data.get("feedback")
    if not isinstance(feedback, str) or not feedback.strip():
        raise AIOutputError("feedback missing")
    return SentenceScores(**scores, feedback=feedback.strip()[:MAX_FEEDBACK])


@dataclass(frozen=True)
class Explanation:
    nuance: str
    contrasts: tuple[tuple[str, str], ...]


def parse_explanation(raw: str) -> Explanation:
    data = extract_json_object(raw)
    nuance = data.get("nuance")
    if not isinstance(nuance, str) or len(nuance.strip()) < 20:
        raise AIOutputError("nuance missing or too short")
    contrasts = []
    for item in (data.get("contrasts") or [])[:3]:
        if isinstance(item, dict) and isinstance(item.get("word"), str) and isinstance(item.get("difference"), str):
            contrasts.append((item["word"].strip()[:40], item["difference"].strip()[:200]))
    return Explanation(nuance.strip()[:700], tuple(contrasts))


ADVANCED_TYPES = ("context_interpretation", "usage_judgement")


def parse_advanced_question(raw: str) -> dict:
    data = extract_json_object(raw)
    qtype = data.get("type")
    if qtype not in ADVANCED_TYPES:
        raise AIOutputError("unknown question type")
    q = {"type": qtype, "prompt": data.get("prompt"), "options": data.get("options"),
         "answer_index": data.get("answer_index"), "explanation": data.get("explanation", ""), "example": ""}
    if not validate_question_dict(q):
        raise AIOutputError("question failed validation")
    return q


def parse_hint(raw: str) -> str:
    data = extract_json_object(raw)
    hint = data.get("hint")
    if not isinstance(hint, str) or len(hint.strip()) < 10:
        raise AIOutputError("hint missing")
    return hint.strip()[:300]
