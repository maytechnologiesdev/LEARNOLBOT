"""Generating a Word or Idiom of the Day draft. Pure: standard library only; the model is passed in.

The model writes a DRAFT. It is never trusted as fact: whatever it says it is unsure about is carried into the
item as a reason to flag it, and the draft goes through the same checks as one typed by hand.
No learner data, Telegram ID or username is ever put in a prompt.
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.cm import channel_content as cc

SYSTEM = ("You write teaching content for an English-learning Telegram channel. Write in British English (spelling, "
          "vocabulary and pronunciation: Received Pronunciation IPA). Be accurate: never invent a meaning, a form or "
          "an idiom. If you are not sure about any field, list that field's name in the 'uncertain' array instead of "
          "guessing. Reply with ONE JSON object and nothing else.")

WORD_SHAPE = """{
  "word": "headword in its dictionary form",
  "spelling": "letters separated by hyphens, e.g. E-L-O-Q-U-E-N-T",
  "ipa": "British IPA between slashes",
  "part_of_speech": "verb | noun | adjective | adverb | pronoun | preposition | conjunction | determiner | interjection",
  "definition": "one clear dictionary-style definition",
  "simple_definition": "the same meaning in very simple English",
  "extra_meanings": ["other senses, if any"],
  "usage_context": "when and how the word is used",
  "formal_informal_notes": "register: formal, informal or neutral, with a short note",
  "common_mistakes": ["typical learner mistakes, each as one short sentence"],
  "synonyms": [], "antonyms": [], "related_words": [],
  "confusable_words": ["word: how it differs"],
  "grammar_forms": {"base": "", "present": "", "past": "", "past participle": "", "present participle": ""},
  "examples": ["at least three natural sentences using the word"],
  "quick_poll": {"question": "under 300 characters", "options": ["2 to 4 options, each under 100 characters"],
                 "correct_index": 0, "explanation": "under 200 characters"},
  "uncertain": ["names of any fields you are not sure about"]
}"""
IDIOM_SHAPE = """{
  "idiom": "the idiom as people say it",
  "meaning": "what it means",
  "simple_explanation": "the meaning in very simple English",
  "context": "where it comes from or how it is used",
  "situations": ["situations where it fits"],
  "register": "formal | informal | conversational | context-specific",
  "examples": ["at least three natural sentences"],
  "common_mistakes": ["typical learner mistakes, each as one short sentence"],
  "similar_idioms": ["idioms with a similar meaning"],
  "when_not_to_use": "situations where it should not be used",
  "uncertain": ["names of any fields you are not sure about"]
}"""
SOUND_SHAPE = """{
  "name": "a plain name for the sound, e.g. Voiceless th",
  "ipa": "the British (RP) IPA symbol between slashes, e.g. /θ/",
  "kind": "vowel | consonant",
  "voicing": "voiced | voiceless",
  "production": "how the sound is made, in two or three clear sentences",
  "tongue": "where the tongue is", "lips": "what the lips do", "teeth": "what the teeth do", "airflow": "how the air moves",
  "example_words_by_position": {"initial": ["word"], "medial": ["word"], "final": ["word"]},
  "confusable_sounds": ["/s/: how it differs, and a pair of words that shows it"],
  "differences": "what separates this sound from the ones it is mixed up with",
  "common_errors": ["typical learner errors, each as one short sentence"],
  "exercises": [{"concept": "making | words | contrast | errors", "title": "short title", "instructions": "what the learner does",
                 "questions": [{"type": "multiple_choice | true_or_false | word_identification | fill_in_the_gap | vocabulary | grammar | sentence_correction | sentence_construction",
                                "text": "under 300 characters", "options": ["2 to 4 options, each under 100 characters"], "correct": "one of the options",
                                "explanation": "under 200 characters"}]}],
  "assessment_questions": [{"concept": "making | words | contrast | errors", "type": "multiple_choice", "text": "", "options": [""], "correct": "", "explanation": ""}],
  "uncertain": ["names of any fields you are not sure about"]
}"""
SOUND_NOTE = ("Every idea needs at least one exercise question: concept 'making' and 'words' always, 'contrast' if you give confusable sounds, "
              "'errors' if you give common errors. Give at least three example words in all and at least three assessment questions, whose concept is "
              "one of those ideas. Do not write any audio: an editor adds that. A true_or_false question has no options and its 'correct' is True or False.")
FORMS_NOTE = ("grammar_forms: for a verb give base, present, past, past participle, present participle; for a noun give "
              "singular and plural; for an adjective or adverb give base, comparative and superlative. Write 'not used' "
              "for a form that does not exist. Use the keys exactly as shown.")


def word_prompt(word: str | None, hint: str | None, avoid: list[str], note: str = "") -> str:
    ask = (f"Write the Word of the Day entry for the word '{word}'." if word else
           "Choose one useful English word for upper-intermediate learners (not rare, not offensive) and write its entry.")
    if hint:
        ask += f" Guidance from the editor: {hint[:300]}"
    if avoid and not word:
        ask += " Do NOT choose any of these, they were used recently: " + ", ".join(avoid[:200]) + "."
    return f"{ask}\n{FORMS_NOTE}\nReturn exactly this JSON shape:\n{WORD_SHAPE}\n{note}".strip()


def idiom_prompt(idiom: str | None, hint: str | None, avoid: list[str], note: str = "") -> str:
    ask = (f"Write the Idiom of the Day entry for the idiom '{idiom}'." if idiom else
           "Choose one common English idiom that learners will meet in real life (not offensive) and write its entry.")
    if hint:
        ask += f" Guidance from the editor: {hint[:300]}"
    if avoid and not idiom:
        ask += " Do NOT choose any of these, they were used recently: " + "; ".join(avoid[:200]) + "."
    return f"{ask}\nReturn exactly this JSON shape:\n{IDIOM_SHAPE}\n{note}".strip()


def sound_prompt(sound: str | None, hint: str | None, avoid: list[str], note: str = "") -> str:
    ask = (f"Write the Sound of the Day lesson for the sound {sound}." if sound else
           "Choose one sound of British English (RP) that learners of English often find hard, and write its lesson.")
    if hint:
        ask += f" Guidance from the editor: {hint[:300]}"
    if avoid and not sound:
        ask += " Do NOT choose any of these, they were used recently: " + "; ".join(avoid[:200]) + "."
    return f"{ask}\n{SOUND_NOTE}\nReturn exactly this JSON shape:\n{SOUND_SHAPE}\n{note}".strip()


class DraftError(ValueError):
    """The model's reply could not be turned into a draft."""


def _json(raw: str) -> dict:
    s = raw.strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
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


def parse(kind: str, raw: str) -> tuple[dict, list[str]]:
    """(cleaned content, fields the model said it was unsure about). Raises DraftError for a reply with no headword."""
    data = _json(raw)
    uncertain = [str(u).strip() for u in (data.get("uncertain") or []) if str(u).strip()][:20]
    data.pop("audio_file_ids", None)                                          # a model never supplies audio: an editor does
    try:
        content = cc.clean(kind, data)
    except ValueError as exc:
        raise DraftError(str(exc)) from None
    head = cc.head_of(kind, content)
    if not head:
        raise DraftError({"word": "the reply had no word", "sound": "the reply had no sound"}.get(kind, "the reply had no idiom"))
    return content, uncertain


def generate(kind: str, generator: Any, subject: str | None, hint: str | None, avoid: list[str],
             retries: int = 1) -> tuple[dict, list[str], str]:
    """Ask the model for a draft. `generator` is an app.gemini TextGenerator. Returns (content, uncertain, model_id).
    One retry on a malformed reply; a provider error (GeneratorError) is left to the caller."""
    build = {"word": word_prompt, "sound": sound_prompt}.get(kind, idiom_prompt)
    note, last = "", None
    for _ in range(retries + 1):
        raw = generator.generate_json(system=SYSTEM, prompt=build(subject, hint, avoid, note), temperature=0.4)
        try:
            content, uncertain = parse(kind, raw)
            return content, uncertain, getattr(generator, "model_id", "")
        except DraftError as exc:
            last = exc
            note = f"Your previous reply was rejected ({exc}). Reply again with ONLY the JSON object in the exact shape requested."
    raise DraftError(str(last))
