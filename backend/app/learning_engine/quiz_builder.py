"""Objective quiz question generation (spec N4 item 4). Pure, stdlib only; scoring is done in code, never by AI.

Types built here: multiple_choice, meaning_identification, synonym, antonym, fill_blank, correct_usage,
sentence_completion (a blanked example with the meaning as a hint) and matching (match 3 words to 3 meanings; the
four options are four different pairings, so it still fits the single-answer button UI).
Every question is a plain dict that is cached as JSON: {type, prompt, options[4], answer_index, explanation, example}.
"""
from __future__ import annotations

import itertools
import random
import re
from dataclasses import dataclass

OPTION_COUNT = 4
TYPES = ("multiple_choice", "meaning_identification", "synonym", "antonym", "fill_blank", "correct_usage",
         "sentence_completion", "matching")
MATCH_SIZE = 3


@dataclass(frozen=True)
class WordFacts:
    word_id: str
    headword: str
    pos: str
    definition: str
    examples: tuple[str, ...] = ()
    synonyms: tuple[str, ...] = ()
    antonyms: tuple[str, ...] = ()
    level: int = 1


@dataclass
class Question:
    type: str
    prompt: str
    options: list[str]
    answer_index: int
    explanation: str
    example: str = ""

    def to_dict(self) -> dict:
        return {"type": self.type, "prompt": self.prompt, "options": self.options, "answer_index": self.answer_index,
                "explanation": self.explanation, "example": self.example}


def _blank(sentence: str, word: str) -> str | None:
    pattern = re.compile(r"\b" + re.escape(word) + r"\w*", re.IGNORECASE)
    return pattern.sub("_____", sentence, count=1) if pattern.search(sentence) else None


def _assemble(correct: str, wrong_pool: list[str], rng: random.Random) -> tuple[list[str], int] | None:
    seen = {correct.lower()}
    wrong: list[str] = []
    for w in wrong_pool:
        if w and w.lower() not in seen:
            seen.add(w.lower())
            wrong.append(w)
    if len(wrong) < OPTION_COUNT - 1:
        return None
    rng.shuffle(wrong)
    options = wrong[:OPTION_COUNT - 1] + [correct]
    rng.shuffle(options)
    return options, options.index(correct)


def _explain(w: WordFacts) -> tuple[str, str]:
    example = w.examples[0] if w.examples else ""
    return f"“{w.headword}” ({w.pos}) means: {w.definition}", example


def feasible_types(w: WordFacts, pool: list[WordFacts]) -> list[str]:
    others = [p for p in pool if p.word_id != w.word_id]
    out = []
    if len(others) >= OPTION_COUNT - 1:
        out += ["multiple_choice", "meaning_identification"]
    if w.synonyms and len(others) >= OPTION_COUNT - 1:
        out.append("synonym")
    if w.antonyms and len(others) >= OPTION_COUNT - 1:
        out.append("antonym")
    if any(_blank(e, w.headword) for e in w.examples) and len(others) >= OPTION_COUNT - 1:
        out.append("fill_blank")
    if w.examples and len(_usage_donors(w, others)) >= OPTION_COUNT - 1:
        out.append("correct_usage")
    if len(others) >= OPTION_COUNT - 1 and any(_blank(e, w.headword) for e in w.examples):
        out.append("sentence_completion")
    if len(_match_partners(w, others)) >= MATCH_SIZE - 1:
        out.append("matching")
    return out


def build_question(w: WordFacts, pool: list[WordFacts], qtype: str, rng: random.Random) -> Question | None:
    """Return a question of `qtype` for `w`, or None if the data cannot support it (caller picks another type)."""
    others = [p for p in pool if p.word_id != w.word_id]
    explanation, example = _explain(w)
    if qtype == "multiple_choice":          # word -> pick the meaning
        built = _assemble(w.definition, [o.definition for o in others], rng)
        prompt = f"What does “{w.headword}” mean?"
    elif qtype == "meaning_identification":  # meaning -> pick the word
        built = _assemble(w.headword, [o.headword for o in others], rng)
        prompt = f"Which word means: {w.definition}"
    elif qtype == "synonym" and w.synonyms:
        built = _assemble(w.synonyms[0], [s for o in others for s in o.synonyms[:1]] + [o.headword for o in others], rng)
        prompt = f"Which word is closest in meaning to “{w.headword}”?"
        if built and any(o.lower() in {s.lower() for s in w.synonyms} and i != built[1] for i, o in enumerate(built[0])):
            built = None                     # a second valid synonym slipped in as a distractor: unfair question
    elif qtype == "antonym" and w.antonyms:
        built = _assemble(w.antonyms[0], [s for o in others for s in o.antonyms[:1]] + [o.headword for o in others], rng)
        prompt = f"Which word is the opposite of “{w.headword}”?"
        if built and any(o.lower() in {s.lower() for s in w.synonyms} for o in built[0]):
            built = None
    elif qtype == "fill_blank":
        sentence = next((b for e in w.examples if (b := _blank(e, w.headword))), None)
        if sentence is None:
            return None
        built = _assemble(w.headword, [o.headword for o in others if o.pos == w.pos] + [o.headword for o in others], rng)
        prompt = f"Choose the word that fits: {sentence}"
    elif qtype == "sentence_completion":
        sentence = next((b for e in reversed(w.examples) if (b := _blank(e, w.headword))), None)
        if sentence is None:
            return None
        built = _assemble(w.headword, [o.headword for o in others if o.pos == w.pos] + [o.headword for o in others], rng)
        prompt = f"Complete the sentence. Hint: the missing word means “{w.definition}”\n\n{sentence}"
    elif qtype == "matching":
        return _build_matching(w, others, rng)
    elif qtype == "correct_usage" and w.examples:
        wrong = [_swap(o.examples[0], o.headword, w.headword) for o in _usage_donors(w, others)]
        built = _assemble(w.examples[0], [x for x in wrong if x], rng)
        prompt = f"Which sentence uses “{w.headword}” correctly?"
    else:
        return None
    if built is None:
        return None
    options, answer = built
    return Question(qtype, prompt, options, answer, explanation, example)


def _match_partners(w: WordFacts, others: list[WordFacts]) -> list[WordFacts]:
    """Other words with a headword and a definition that differ from every other entry (so the pairing is unique)."""
    seen_heads, seen_defs = {w.headword.lower()}, {w.definition.lower()}
    out: list[WordFacts] = []
    for o in others:
        if o.headword.lower() in seen_heads or o.definition.lower() in seen_defs:
            continue
        seen_heads.add(o.headword.lower())
        seen_defs.add(o.definition.lower())
        out.append(o)
    return out


def _build_matching(w: WordFacts, others: list[WordFacts], rng: random.Random) -> Question | None:
    partners = _match_partners(w, others)
    if len(partners) < MATCH_SIZE - 1:
        return None
    rng.shuffle(partners)
    words = [w, *partners[:MATCH_SIZE - 1]]
    rng.shuffle(words)                                   # numbered words, in the order shown
    meanings = list(words)
    rng.shuffle(meanings)                                # lettered meanings, in the order shown
    letters = "ABC"[:MATCH_SIZE]
    truth = tuple(meanings.index(x) for x in words)      # number i -> letter index
    pairings = [p for p in itertools.permutations(range(MATCH_SIZE)) if p != truth]
    if len(pairings) < OPTION_COUNT - 1:
        return None
    rng.shuffle(pairings)

    def label(p: tuple[int, ...]) -> str:
        return ", ".join(f"{i + 1}-{letters[j]}" for i, j in enumerate(p))

    options = [label(truth)] + [label(p) for p in pairings[:OPTION_COUNT - 1]]
    rng.shuffle(options)
    nums = "\n".join(f"{i + 1}. {x.headword}" for i, x in enumerate(words))
    defs = "\n".join(f"{letters[i]}. {x.definition}" for i, x in enumerate(meanings))
    prompt = f"Match each word with its meaning.\n\n{nums}\n\n{defs}\n\nWhich pairing is correct?"
    explanation = " ".join(f"“{x.headword}” ({x.pos}) means: {x.definition}" for x in words)
    _, example = _explain(w)
    return Question("matching", prompt, options, options.index(label(truth)), explanation, example)


def _usage_donors(w: WordFacts, others: list[WordFacts]) -> list[WordFacts]:
    """Wrong-usage distractors put the target word into another word's sentence. Only words of a DIFFERENT part of
    speech are used, so the swapped sentence is (almost always) genuinely wrong and never a second right answer."""
    return [o for o in others if o.examples and o.pos != w.pos]


def _swap(sentence: str, old: str, new: str) -> str | None:
    pattern = re.compile(r"\b" + re.escape(old) + r"\w*", re.IGNORECASE)
    return pattern.sub(new, sentence, count=1) if pattern.search(sentence) else None


def build_for_word(w: WordFacts, pool: list[WordFacts], rng: random.Random, count: int = 3) -> list[Question]:
    """Up to `count` distinct-type questions for one word (cached ahead of time)."""
    types = feasible_types(w, pool)
    rng.shuffle(types)
    out: list[Question] = []
    for t in types:
        q = build_question(w, pool, t, rng)
        if q is not None:
            out.append(q)
        if len(out) >= count:
            break
    return out


def score_answer(answer_index: int, chosen_index: int | None) -> bool:
    """Scoring is code, not AI. 'Not answered' is never correct."""
    return chosen_index is not None and chosen_index == answer_index


def validate_question_dict(q: dict) -> bool:
    try:
        return (isinstance(q["prompt"], str) and q["prompt"].strip() != "" and isinstance(q["options"], list)
                and len(q["options"]) == OPTION_COUNT and all(isinstance(o, str) and o.strip() for o in q["options"])
                and len({o.lower() for o in q["options"]}) == OPTION_COUNT
                and isinstance(q["answer_index"], int) and not isinstance(q["answer_index"], bool)
                and 0 <= q["answer_index"] < OPTION_COUNT and isinstance(q.get("explanation", ""), str))
    except (KeyError, TypeError):
        return False
