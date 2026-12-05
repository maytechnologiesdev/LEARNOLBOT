"""Exact, lemma and fuzzy duplicate detection over normalised headwords. Stdlib only.

  exact  -> ERROR   (same headword already exists in a live state)
  lemma  -> ERROR   (same dictionary entry in another form: 'running' when 'run' exists)
  fuzzy  -> WARNING (a reviewer decides: spelling variants, near-twins like 'affect'/'effect')
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from app.vocabulary.lemma import lemmatize


def normalize(word: str) -> str:
    """Canonical form for comparison: lower-case letters and inner hyphens only."""
    return re.sub(r"[^a-z-]", "", word.lower().strip()).strip("-")


def edit_distance(a: str, b: str, limit: int) -> int:
    """Levenshtein distance, early-exiting once it must exceed `limit` (returns limit + 1)."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        row_min = cur[0]
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            row_min = min(row_min, cur[j])
        if row_min > limit:
            return limit + 1
        prev = cur
    return prev[-1]


def fuzzy_limit(length: int) -> int:
    """Allowed edit distance for a 'near duplicate' warning. Short words only match exactly."""
    if length <= 5:
        return 0
    if length <= 9:
        return 1
    if length <= 15:
        return 2
    return 3


@dataclass(frozen=True)
class DuplicateHit:
    kind: str           # exact | lemma | fuzzy
    other: str          # the existing headword
    other_id: str | None = None


class DuplicateIndex:
    """In-memory index of live words. Built once per job/import, updated as words are accepted."""

    def __init__(self, entries: list[tuple[str, str | None]] | None = None):
        self._exact: dict[str, tuple[str, str | None]] = {}
        self._lemma: dict[str, tuple[str, str | None]] = {}
        self._by_initial: dict[str, list[tuple[str, str, str | None]]] = defaultdict(list)
        for headword, ident in entries or []:
            self.add(headword, ident)

    def __len__(self) -> int:
        return len(self._exact)

    def add(self, headword: str, ident: str | None = None) -> None:
        norm = normalize(headword)
        if not norm or norm in self._exact:
            return
        self._exact[norm] = (headword, ident)
        self._lemma.setdefault(lemmatize(norm), (headword, ident))
        self._by_initial[norm[0]].append((norm, headword, ident))

    def headwords(self) -> list[str]:
        return [h for h, _ in self._exact.values()]

    def check(self, headword: str) -> list[DuplicateHit]:
        norm = normalize(headword)
        if not norm:
            return []
        if norm in self._exact:
            other, ident = self._exact[norm]
            return [DuplicateHit("exact", other, ident)]
        lem = lemmatize(norm)
        if lem in self._lemma:                     # exact was handled above, so this is another form
            other, ident = self._lemma[lem]
            return [DuplicateHit("lemma", other, ident)]
        limit = fuzzy_limit(len(norm))
        hits: list[DuplicateHit] = []
        if limit:
            for other_norm, other, ident in self._by_initial.get(norm[0], ()):
                if abs(len(other_norm) - len(norm)) <= limit and edit_distance(norm, other_norm, limit) <= limit:
                    hits.append(DuplicateHit("fuzzy", other, ident))
                    if len(hits) >= 3:
                        break
        return hits
