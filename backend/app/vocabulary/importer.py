"""CSV / JSON bulk import: parse + validate every row, return a report. No database here (stdlib only).

Rows are independent: a bad row never blocks or corrupts a good one, and nothing is half-valid
(a row is either a fully validated WordDraft or a listed failure). Persistence is done by
VocabularyService.import_rows() in ONE transaction using a savepoint per row.

CSV columns (header row required; extra columns are rejected so typos are noticed):
  word, level, topic, pos, definition, example, example2, synonyms, antonyms, related,
  ipa, syllables, etymology, mistakes, usage         (list columns are separated with '|')
JSON: a list of objects using the strict schema in draft.py (level and topic required).
"""
from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field

from app.vocabulary.draft import SchemaError, WordDraft, parse_word
from app.vocabulary.duplicates import DuplicateIndex
from app.vocabulary.validators import CheckReport, check_word

MAX_IMPORT_BYTES = 2 * 1024 * 1024
MAX_IMPORT_ROWS = 2000
CSV_COLUMNS = ("word", "level", "topic", "pos", "definition", "example", "example2", "synonyms", "antonyms",
               "related", "ipa", "syllables", "etymology", "mistakes", "usage")
_REQUIRED_CSV = ("word", "level", "topic", "pos", "definition", "example", "ipa")


@dataclass
class RowFailure:
    row: int
    headword: str
    problems: list[str]


@dataclass
class ImportRow:
    row: int
    draft: WordDraft
    level: int
    report: CheckReport


@dataclass
class ImportReport:
    total: int = 0
    accepted: list[ImportRow] = field(default_factory=list)
    failures: list[RowFailure] = field(default_factory=list)
    file_error: str | None = None

    def summary(self, max_lines: int = 15) -> str:
        if self.file_error:
            return f"Import rejected: {self.file_error}"
        lines = [f"Rows read: {self.total}  |  accepted: {len(self.accepted)}  |  failed: {len(self.failures)}"]
        for f in self.failures[:max_lines]:
            lines.append(f"Row {f.row} ({f.headword or '?'}): {'; '.join(f.problems[:3])}")
        if len(self.failures) > max_lines:
            lines.append(f"…and {len(self.failures) - max_lines} more failed rows.")
        return "\n".join(lines)


def _split(value: str) -> list[str]:
    return [v.strip() for v in (value or "").split("|") if v.strip()]


def _csv_row_to_raw(row: dict[str, str]) -> tuple[dict, str | None]:
    level_text = (row.get("level") or "").strip()
    if not level_text.isdigit():
        return {}, "level must be a whole number from 1 to 5"
    examples = [e for e in ((row.get("example") or "").strip(), (row.get("example2") or "").strip()) if e]
    raw = {
        "headword": (row.get("word") or "").strip(), "level": int(level_text), "topic": (row.get("topic") or "").strip(),
        "senses": [{"pos": (row.get("pos") or "").strip().lower(), "definition": (row.get("definition") or "").strip(),
                    "examples": examples}],
        "synonyms": _split(row.get("synonyms", "")), "antonyms": _split(row.get("antonyms", "")),
        "related": _split(row.get("related", "")),
        "pronunciation": {"ipa": (row.get("ipa") or "").strip(), "syllables": (row.get("syllables") or "").strip()},
        "etymology": (row.get("etymology") or "").strip(), "common_mistakes": (row.get("mistakes") or "").strip(),
        "usage_note": (row.get("usage") or "").strip(),
    }
    return raw, None


def _raw_rows(content: bytes, filename: str) -> tuple[list[tuple[int, dict, str | None]], str | None]:
    if len(content) > MAX_IMPORT_BYTES:
        return [], f"file is larger than {MAX_IMPORT_BYTES // (1024 * 1024)} MB"
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return [], "file must be UTF-8 text"
    name = filename.lower()
    if name.endswith(".json"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            return [], f"invalid JSON ({exc.msg} at line {exc.lineno})"
        if not isinstance(data, list):
            return [], "JSON must be a list of word objects"
        return [(i, item, None) for i, item in enumerate(data, 1)], None
    if name.endswith(".csv"):
        reader = csv.DictReader(io.StringIO(text))
        header = [h.strip().lower() for h in (reader.fieldnames or [])]
        missing = [c for c in _REQUIRED_CSV if c not in header]
        unknown = [h for h in header if h and h not in CSV_COLUMNS]
        if missing:
            return [], f"missing column(s): {', '.join(missing)}"
        if unknown:
            return [], f"unknown column(s): {', '.join(unknown[:5])}"
        reader.fieldnames = header
        out = []
        for i, row in enumerate(reader, 1):
            if None in row:                       # more cells than headers
                out.append((i, {}, "row has more cells than columns"))
                continue
            raw, err = _csv_row_to_raw(row)
            out.append((i, raw, err))
        return out, None
    return [], "use a .csv or .json file"


def build_report(content: bytes, filename: str, *, index: DuplicateIndex, freq=None, length_overrides=None,
                 max_rows: int = MAX_IMPORT_ROWS) -> ImportReport:
    rows, file_error = _raw_rows(content, filename)
    report = ImportReport(file_error=file_error)
    if file_error:
        return report
    if len(rows) > max_rows:
        report.file_error = f"too many rows ({len(rows)}); the limit is {max_rows} per file"
        return report
    report.total = len(rows)
    seen = DuplicateIndex()                       # catches duplicates INSIDE the file as well
    for number, raw, early_error in rows:
        head = str(raw.get("headword", "")) if isinstance(raw, dict) else ""
        if early_error:
            report.failures.append(RowFailure(number, head, [early_error]))
            continue
        try:
            draft = parse_word(raw)
        except SchemaError as exc:
            report.failures.append(RowFailure(number, head, exc.problems))
            continue
        if draft.level is None:
            report.failures.append(RowFailure(number, head, ["level is required in an import"]))
            continue
        result = check_word(draft, draft.level, index=index, freq=freq, length_overrides=length_overrides)
        in_file = seen.check(draft.headword)
        problems = list(result.errors)
        if any(h.kind in ("exact", "lemma") for h in in_file):
            problems.append("duplicate of an earlier row in this file")
        if problems:
            report.failures.append(RowFailure(number, draft.headword, problems))
            continue
        seen.add(draft.headword)
        report.accepted.append(ImportRow(number, draft, draft.level, result))
    return report
