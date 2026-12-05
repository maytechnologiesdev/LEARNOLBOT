"""Drafting a lesson plan with the AI helper. Pure: standard library only; the model is passed in.

Like the Word and Idiom drafts of Phase 1: the model writes a DRAFT, never trusted as fact. What it says it is unsure about is kept and
makes the lesson 'flagged', so it waits for an admin. The draft goes through exactly the same validation as one typed by hand
(class_rules.validate_lesson). No learner data, Telegram ID, username or message is ever put in a prompt; the only group information
used is the NAMES of concepts that need revising and the NUMBER of mistakes in each category.
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.cm import class_rules as K
from app.cm import session_rules as R

SYSTEM = ("You write lesson plans for a live English class held in a Telegram group. Write in British English (spelling, vocabulary). Be accurate: "
          "never invent a rule, a form or an example. If you are not sure about anything, add the name of that part to the 'uncertain' array "
          "instead of guessing. Reply with ONE JSON object and nothing else.")

SHAPE = """{
  "topic": "short title, under 100 characters",
  "intro": "two or three sentences telling learners what the class is about and why it helps them",
  "objectives": ["what the learners will be able to do, 3 to 5 items"],
  "understand": ["short statements of what they should understand by the end, 2 to 4 items"],
  "estimated_minutes": 45,
  "sections": [
    {"title": "section title", "concepts": [
      {"name": "the single idea, under 80 characters",
       "explanation": "clear teaching text, simple English; you may use <b> and <i> only",
       "examples": ["2 to 4 short examples"],
       "confusions": ["typical learner confusions, one short sentence each"],
       "reteach": [{"explanation": "a DIFFERENT way to explain it", "examples": ["new examples"], "confusions": []}],
       "questions": [{"type": "multiple_choice | sentence_correction | fill_in_the_gap | word_identification | grammar | vocabulary | true_or_false | sentence_construction",
                      "text": "the question, under 300 characters", "options": ["2 to 4 options, each under 100 characters"],
                      "correct": "the correct option, copied exactly from options", "explanation": "why, under 200 characters"}]}]}],
  "assessment": [{"concept": "a concept name used above", "type": "multiple_choice", "text": "...", "options": ["..."], "correct": "...", "explanation": "..."}],
  "practice": [{"concept": "a concept name used above", "type": "fill_in_the_gap | sentence_correction | sentence_construction | short_answer | vocabulary | grammar | multiple_choice",
                "text": "the question, under 600 characters", "options": ["leave empty if the learner types the answer"],
                "correct": "the model answer", "marking_rule": "accepted (typed) or leave out when options are given",
                "accepted": ["other wording that is also right"], "explanation": "why, under 400 characters",
                "wrong_notes": {"a common wrong answer": "why it is wrong"}, "examples": ["one or two extra examples"]}],
  "uncertain": ["names of any parts you are not sure about"]
}"""


def prompt(topic: str | None, hint: str | None, revise: list[str], recent: list[str], mistake_counts: dict[str, int], note: str = "") -> str:
    ask = (f"Write a lesson plan on the topic '{topic}'." if topic else
           "Choose one useful topic for upper-intermediate learners of English (not a topic used recently) and write a lesson plan on it.")
    if hint:
        ask += f" Guidance from the editor: {hint[:300]}"
    if revise:
        ask += " These ideas need revising with the group, so include them where they fit: " + "; ".join(revise[:8]) + "."
    if recent and not topic:
        ask += " Do NOT choose any of these topics, they were used recently: " + "; ".join(recent[:60]) + "."
    if mistake_counts:
        ask += " The group's written mistakes this fortnight, by category (counts only): " + ", ".join(f"{k} {v}" for k, v in mistake_counts.items()) + "."
    rules = ("Rules: 2 to 4 sections, each with 1 to 3 concepts. Every concept has at least two questions (the last one is used in the final "
             "assessment if you write none) and one 'reteach' entry that explains it differently. Questions are answered by choosing an option in a poll. "
             "Write 4 to 8 assessment questions, each tied to a concept by name. "
             "Also write 8 to 12 'practice' questions for the take-away assignment, tied to concepts by name, that are DIFFERENT from the class questions; "
             "about half should be typed answers (empty options) marked 'accepted', each with its other correct wordings in 'accepted'.")
    return f"{ask}\n{rules}\nReturn exactly this JSON shape:\n{SHAPE}\n{note}".strip()


class DraftError(ValueError):
    """The model's reply could not be turned into a lesson."""


def _json(raw: str) -> dict:
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    try:
        data = json.loads(s)
    except ValueError:
        m = re.search(r"\{.*\}", s, re.S)
        if not m:
            raise DraftError("the reply was not JSON") from None
        try:
            data = json.loads(m.group(0))
        except ValueError:
            raise DraftError("the reply was not valid JSON") from None
    if not isinstance(data, dict):
        raise DraftError("the reply was not a JSON object")
    return data


def parse(raw: str) -> tuple[dict, list[str]]:
    """(the validated lesson, the parts the model was unsure about). Raises DraftError with the reason."""
    data = _json(raw)
    uncertain = [str(u).strip()[:80] for u in (data.get("uncertain") or []) if str(u).strip()][:20]
    try:
        return K.validate_lesson(data), uncertain
    except ValueError as exc:
        raise DraftError(str(exc)) from None


def generate(generator: Any, topic: str | None, hint: str | None, revise: list[str], recent: list[str], mistake_counts: dict[str, int],
             retries: int = 1) -> tuple[dict, list[str], str]:
    """(lesson, uncertain, model id). One retry that tells the model what was wrong; a provider error is left to the caller."""
    note, last = "", None
    for _ in range(retries + 1):
        raw = generator.generate_json(system=SYSTEM, prompt=prompt(topic, hint, revise, recent, mistake_counts, note), temperature=0.4, timeout=90.0)
        try:
            lesson, uncertain = parse(raw)
            return lesson, uncertain, getattr(generator, "model_id", "")
        except DraftError as exc:
            last = exc
            note = f"Your previous reply was rejected ({exc}). Reply again with ONLY the JSON object in the exact shape requested."
    raise DraftError(str(last))
