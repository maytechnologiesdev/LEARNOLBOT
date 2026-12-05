"""Automatic checks run on every word before it can enter the review queue (and again before publish).

Errors block the word. Warnings travel with it into the review queue so a human sees them.
Stdlib only: the DuplicateIndex and frequency provider are passed in.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.vocabulary.difficulty import FrequencyProvider, classify
from app.vocabulary.draft import WordDraft
from app.vocabulary.duplicates import DuplicateIndex, normalize
from app.vocabulary.lemma import looks_inflected
from app.vocabulary.level_policy import (ABSOLUTE_MAX_WORD_LENGTH, check_text_for_level, count_letters,
                                         minimum_level_for_length, profile_for)


@dataclass
class CheckReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    length: int = 0
    difficulty_score: float | None = None
    zipf: float | None = None
    suggested_level: int | None = None
    duplicate_of: str | None = None

    @property
    def ok(self) -> bool:
        return not self.errors


def _contains_headword(sentence: str, headword: str) -> bool:
    h = normalize(headword)
    stem = h[: max(4, len(h) - 3)]
    return any(normalize(tok).startswith(stem) for tok in sentence.replace("-", " ").split())


def check_word(draft: WordDraft, level: int, *, index: DuplicateIndex | None = None,
               freq: FrequencyProvider | None = None, length_overrides: dict | None = None,
               fuzzy_is_error: bool = False) -> CheckReport:
    rep = CheckReport()
    p = profile_for(level, length_overrides)
    rep.length = count_letters(draft.headword)

    # ---- length vs level (the beginner-protection rule)
    if rep.length > ABSOLUTE_MAX_WORD_LENGTH:
        rep.errors.append(f"headword has {rep.length} letters; the maximum is {ABSOLUTE_MAX_WORD_LENGTH}")
    elif rep.length > p.max_len:
        need = minimum_level_for_length(rep.length, length_overrides)
        rep.errors.append(f"'{draft.headword}' has {rep.length} letters; Level {level} allows at most {p.max_len}. "
                          f"It needs Level {need} or higher")
    elif rep.length < p.min_len:
        rep.warnings.append(f"only {rep.length} letters; Level {level} words are normally {p.min_len}+ letters")

    # ---- learner-visible terms must also fit the level (no expert synonyms on a beginner card)
    for kind, terms in (("synonym", draft.synonyms), ("antonym", draft.antonyms), ("related word", draft.related)):
        for term in terms:
            for part in term.split():
                if count_letters(part) > p.max_len:
                    rep.errors.append(f"{kind} '{term}' is too long for Level {level} (max {p.max_len} letters)")
                    break
            if normalize(term) == normalize(draft.headword):
                rep.errors.append(f"{kind} repeats the headword")
    if set(map(str.lower, draft.synonyms)) & set(map(str.lower, draft.antonyms)):
        rep.errors.append("a word cannot be both a synonym and an antonym")

    # ---- examples must use the word; every explanatory text must be readable at this level
    for s_i, sense in enumerate(draft.senses, 1):
        for ex in sense.examples:
            if not _contains_headword(ex, draft.headword):
                rep.errors.append(f"sense {s_i}: example does not use the word: “{ex[:60]}”")
        texts = [("definition", sense.definition), *[("example", e) for e in sense.examples]]
        for label, text in texts:
            for issue in check_text_for_level(text, level, draft.headword, length_overrides):
                rep.errors.append(f"sense {s_i} {label}: {issue}")
    for label, text in (("etymology", draft.etymology), ("usage note", draft.usage_note),
                        ("common mistakes", draft.common_mistakes)):
        for issue in check_text_for_level(text, level, draft.headword, length_overrides) if text else []:
            rep.errors.append(f"{label}: {issue}")
    if normalize(draft.headword) in {normalize(w) for s in draft.senses for w in s.definition.split()[:1]}:
        rep.warnings.append("definition starts with the headword itself")

    # ---- lemma / duplicates
    base = looks_inflected(draft.headword)
    if base:
        rep.warnings.append(f"looks like an inflected form of '{base}'; headwords should be base forms")
    if index is not None:
        for hit in index.check(draft.headword):
            if hit.kind in ("exact", "lemma"):
                rep.errors.append(f"duplicate ({hit.kind}): '{hit.other}' already exists")
                rep.duplicate_of = rep.duplicate_of or hit.other
            else:
                (rep.errors if fuzzy_is_error else rep.warnings).append(f"very similar to existing '{hit.other}'")
                rep.duplicate_of = rep.duplicate_of or hit.other

    # ---- difficulty classification (admin level stays authoritative)
    result = classify(draft.headword, level, freq, length_overrides)
    rep.difficulty_score, rep.zipf, rep.suggested_level = result.score, result.zipf, result.suggested_level
    if result.warning:
        rep.warnings.append(result.warning)
    return rep
