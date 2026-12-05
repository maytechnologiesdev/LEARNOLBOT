"""Tiny rule-based lemmatiser, used ONLY to spot inflected headwords and same-lemma duplicates.

It is deliberately conservative: when unsure it returns the word unchanged. Humans review everything
in v1, so a missed inflection costs a glance; a wrong merge would cost a good word.
"""
from __future__ import annotations

import re

_IRREGULAR = {
    "went": "go", "gone": "go", "was": "be", "were": "be", "been": "be", "children": "child", "men": "man",
    "women": "woman", "feet": "foot", "teeth": "tooth", "mice": "mouse", "geese": "goose", "people": "person",
    "better": "good", "best": "good", "worse": "bad", "worst": "bad", "ran": "run", "saw": "see", "seen": "see",
    "took": "take", "taken": "take", "wrote": "write", "written": "write", "broke": "break", "broken": "break",
    "thought": "think", "bought": "buy", "brought": "bring", "taught": "teach", "caught": "catch",
}
# Words that look inflected but are base forms.
_PROTECTED = {
    "news", "series", "species", "bias", "gas", "lens", "chaos", "bus", "plus", "focus", "virus", "status",
    "campus", "bonus", "census", "genius", "circus", "atlas", "canvas", "analysis", "basis", "crisis",
    "thesis", "diagnosis", "synopsis", "hypothesis", "emphasis", "oasis", "axis", "tennis", "physics",
    "mathematics", "economics", "politics", "ethics", "statistics", "business", "address", "success",
    "process", "access", "princess", "witness", "illness", "darkness", "happiness", "embassy", "need",
    "bed", "red", "hundred", "sacred", "kindred", "shed", "speed", "breed", "weed", "seed", "feed",
    "during", "morning", "evening", "ceiling", "building", "king", "ring", "sing", "string", "spring",
    "thing", "wing", "bring", "sting", "swing", "cling", "sling", "fling", "wring",
}
_VOWELS = "aeiou"


def lemmatize(word: str) -> str:
    w = re.sub(r"[^a-z-]", "", word.lower().strip())
    if not w or w in _PROTECTED:
        return w
    if w in _IRREGULAR:
        return _IRREGULAR[w]
    if len(w) <= 3:
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("ied") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("ing") and len(w) > 5:
        stem = w[:-3]
        if len(stem) > 2 and stem[-1] == stem[-2] and stem[-1] not in _VOWELS + "lsz":
            return stem[:-1]                       # running -> run
        if stem and stem[-1] not in _VOWELS and stem[-2:-1] in tuple(_VOWELS) and len(stem) <= 4:
            return stem + "e"                      # making -> make, hoping -> hope
        return stem
    if w.endswith("ed") and len(w) > 4:
        stem = w[:-2]
        if len(stem) > 2 and stem[-1] == stem[-2] and stem[-1] not in _VOWELS + "lsz":
            return stem[:-1]                       # stopped -> stop
        if stem.endswith(("at", "iz", "ur", "as", "ov", "iv")):
            return stem + "e"                      # created -> create
        return stem
    if w.endswith(("sses", "xes", "ches", "shes", "zes")):
        return w[:-2]
    if w.endswith("s") and not w.endswith(("ss", "us", "is")) and len(w) > 3:
        return w[:-1]
    return w


def looks_inflected(word: str) -> str | None:
    """The suggested base form if `word` looks like an inflection of something else, else None."""
    base = lemmatize(word)
    norm = re.sub(r"[^a-z-]", "", word.lower())
    return base if base and base != norm else None
