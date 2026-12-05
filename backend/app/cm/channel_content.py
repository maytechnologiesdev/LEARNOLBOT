"""Phase 1 content rules for Word of the Day and Idiom of the Day. Pure: standard library only.

Three jobs:
  1. clean what an admin types or a generator returns into one stored shape (`clean_word`, `clean_idiom`);
  2. check it (`check_word`, `check_idiom`) into a Report with three kinds of finding:
       blocking   the post could not be built or would be wrong. Nobody can approve it until it is fixed.
       uncertain  something that needs a person's eye (unverified, odd IPA, American spelling...). Flagged, never
                  published as fact until an admin approves it.
       warnings   worth knowing, never stops anything (no antonyms given, no audio...).
  3. decide the status (`decide`): approved only when nothing is blocking, nothing is uncertain and a validation
     source has confirmed definition, IPA, forms and examples. With no source configured (open item in the build
     document) nothing can reach 'approved' on its own: it is flagged and waits for an admin.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

KINDS = ("word", "idiom", "sound")
STATUSES = ("draft", "flagged", "approved", "scheduled", "published", "skipped")
LIVE_STATUSES = ("draft", "flagged", "approved", "scheduled")          # items that still occupy a place in the bank
USABLE_STATUSES = ("approved", "scheduled")                            # items that may be posted
REGISTERS = ("formal", "informal", "conversational", "context-specific")

WORD_TEXT = ("word", "spelling", "ipa", "part_of_speech", "definition", "simple_definition", "usage_context",
             "formal_informal_notes")
WORD_LISTS = ("extra_meanings", "common_mistakes", "synonyms", "antonyms", "related_words", "confusable_words", "examples")
IDIOM_TEXT = ("idiom", "meaning", "simple_explanation", "context", "register", "when_not_to_use")
IDIOM_LISTS = ("situations", "examples", "common_mistakes", "similar_idioms")

# Fields that are whole sentences (capital first letter, final full stop); the rest are words or short phrases.
WORD_SENTENCE_TEXT = ("definition", "simple_definition", "usage_context", "formal_informal_notes")
WORD_SENTENCE_LISTS = ("extra_meanings", "common_mistakes", "examples", "confusable_words")
IDIOM_SENTENCE_TEXT = ("meaning", "simple_explanation", "context", "when_not_to_use")
IDIOM_SENTENCE_LISTS = ("examples", "common_mistakes")

MAX_TEXT = 1500
MAX_ITEM = 500
MAX_LIST = 20
POLL_QUESTION_MAX, POLL_OPTION_MAX, POLL_EXPLANATION_MAX = 300, 100, 200      # Telegram's limits for a quiz poll

# Section 'Word of the Day content': forms by class of word. Every key must be present; the value may say "not used".
FORMS_BY_POS: dict[str, tuple[str, ...]] = {
    "verb": ("base", "present", "past", "past participle", "present participle"),
    "noun": ("singular", "plural"),
    "adjective": ("base", "comparative", "superlative"),
    "adverb": ("base", "comparative", "superlative"),
}
OTHER_POS = ("pronoun", "preposition", "conjunction", "determiner", "interjection", "article", "numeral", "phrasal verb",
             "modal verb", "auxiliary verb", "particle")
KNOWN_POS = tuple(FORMS_BY_POS) + OTHER_POS

# Unambiguous American spellings only (-ize is left alone: Oxford British spelling uses it).
US_SPELLINGS: dict[str, str] = {
    "color": "colour", "colors": "colours", "colored": "coloured", "favor": "favour", "favorite": "favourite",
    "honor": "honour", "behavior": "behaviour", "neighbor": "neighbour", "labor": "labour", "humor": "humour",
    "flavor": "flavour", "harbor": "harbour", "rumor": "rumour", "vapor": "vapour", "center": "centre",
    "centers": "centres", "theater": "theatre", "fiber": "fibre", "liter": "litre", "meter": "metre",
    "defense": "defence", "offense": "offence", "license": "licence", "gray": "grey", "analyze": "analyse",
    "analyzed": "analysed", "paralyze": "paralyse", "catalog": "catalogue", "dialog": "dialogue", "traveling": "travelling",
    "traveled": "travelled", "traveler": "traveller", "canceled": "cancelled", "canceling": "cancelling",
    "modeling": "modelling", "jewelry": "jewellery", "pajamas": "pyjamas", "aluminum": "aluminium", "skeptic": "sceptic",
    "plow": "plough", "tire": "tyre", "fulfill": "fulfil", "enrollment": "enrolment", "mom": "mum", "program": "programme",
    "check": "cheque", "curb": "kerb", "draft": "draught", "gotten": "got", "sidewalk": "pavement", "vacation": "holiday",
}
# Words that are correct British spellings in some senses (computing 'program', verb 'license', 'check', 'draft', 'tire',
# 'meter' as a device, 'curb' as a verb). Too many false alarms, so they are never reported.
US_AMBIGUOUS = {"program", "check", "draft", "tire", "meter", "curb", "license"}

_STOP = {"the", "and", "for", "with", "its", "his", "her", "your", "one", "out", "off", "all"}
_PLACEHOLDER = re.compile(r"\b(todo|tbd|lorem ipsum|placeholder|xxx+)\b", re.I)


# ------------------------------------------------------------------ typography: what a reader sees in the channel
_ABBREV = re.compile(r"\b(?:e\.g|i\.e|etc|vs|Mr|Mrs|Ms|Dr|St|a\.m|p\.m)\.$", re.I)


def tidy_phrase(s: str) -> str:
    """Typographic clean-up of a phrase, without adding a full stop or changing capitals: curly quotes and apostrophes,
    a real ellipsis, spaced en dashes, no space before punctuation and one after it."""
    s = _text(s)
    if not s:
        return s
    s = s.replace("...", "\u2026").replace("\u2026.", "\u2026")
    s = re.sub(r"\s*(?:--|\u2014)\s*", " \u2013 ", s)                 # one dash style: a spaced en dash (British)
    s = re.sub(r"(?<=\s)-(?=\s)", "\u2013", s)
    s = re.sub(r"\s+([,.;:!?\u2026])", r"\1", s)                      # no space before punctuation
    s = re.sub(r"([,;:!?])(?=[A-Za-z\u00c0-\u024f])", r"\1 ", s)       # one space after it
    s = re.sub(r"(?<=[a-z\u00e0-\u024f])\.(?=[A-Z])", ". ", s)         # 'end.Next' -> 'end. Next'
    s = re.sub(r'"([^"\n]+)"', "\u201c\\1\u201d", s)                  # "double" -> curly
    s = re.sub(r"(?<![\w\u2019])'([^'\n]+?)'(?![\w])", "\u2018\\1\u2019", s)   # 'single' -> curly
    s = re.sub(r"(?<=[A-Za-z])'(?=[A-Za-z])", "\u2019", s)            # don't -> don’t
    s = re.sub(r"(?<=[A-Za-z])'(?=\s|$)", "\u2019", s)               # students' -> students’
    s = s.replace('"', "\u201d") if s.count('"') == 1 else s
    return re.sub(r"[ \t]{2,}", " ", s).strip()


def tidy_sentence(s: str) -> str:
    """tidy_phrase, then a capital first letter and a final full stop (or the ? ! … already there, even inside closing
    quotes). Text that starts with a symbol is left alone apart from that: only letters are capitalised."""
    s = tidy_phrase(s)
    if not s:
        return s
    for i, ch in enumerate(s):
        if ch.isalpha():
            if ch.islower() and not (i + 1 < len(s) and s[i + 1] == "." and i + 2 < len(s) and s[i + 2].islower()):
                s = s[:i] + ch.upper() + s[i + 1:]
            break
        if ch.isdigit():
            break
    core = s.rstrip("\u201d\u2019)\"'")
    if core and core[-1] not in ".!?\u2026:" and not _ABBREV.search(core):
        s += "."                                          # British style: the full stop goes after a closing quote
    return s


def tidy_question(s: str) -> str:
    s = tidy_sentence(s)
    return s[:-1] + "?" if s.endswith(".") else s


def _sentences(items: list[str]) -> list[str]:
    return [t for t in (tidy_sentence(i) for i in items) if t]


def _phrases(items: list[str]) -> list[str]:
    return [t for t in (tidy_phrase(i) for i in items) if t]


# ------------------------------------------------------------------ normalising
def norm_key(text: str, kind: str = "word") -> str:
    """The key repetition checks compare: no accents, case, punctuation or spacing. An idiom loses a leading 'to '."""
    s = unicodedata.normalize("NFKD", str(text or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = s.replace("'", "").replace("\u2019", "")
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    if kind == "idiom" and s.startswith("to ") and len(s.split()) > 2:
        s = s[3:]
    return s


def _text(value: Any) -> str:
    if value is None:
        return ""
    s = str(value).replace("\r\n", "\n").replace("\r", "\n")
    s = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in s.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def _line_items(value: Any) -> list[str]:
    """A list, or a textarea with one item per line. Bullets and numbers are stripped; duplicates dropped."""
    if value is None:
        return []
    raw = value if isinstance(value, (list, tuple)) else str(value).replace("\r\n", "\n").split("\n")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        s = re.sub(r"^\s*(?:[-*\u2022\u25cf]|\d{1,2}[.)])\s*", "", _text(item).replace("\n", " ")).strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out


def _forms(value: Any) -> dict[str, str]:
    if isinstance(value, dict):
        pairs = [(str(k), str(v)) for k, v in value.items()]
    else:
        pairs = []
        for line in _line_items(value):
            if ":" in line:
                k, v = line.split(":", 1)
                pairs.append((k, v))
    out: dict[str, str] = {}
    for k, v in pairs:
        k, v = _text(k).lower().rstrip(":"), _text(v)
        if k and v:
            out[k] = v
    return out


def clean_poll(value: Any) -> dict | None:
    """{'question','options','correct_index','explanation'} or None when nothing was given."""
    if not isinstance(value, dict):
        return None
    options = _line_items(value.get("options"))
    try:
        correct = int(value.get("correct_index")) if value.get("correct_index") not in (None, "") else None
    except (TypeError, ValueError):
        correct = None
    q = _text(value.get("question"))
    if not (q or options or correct is not None):
        return None
    return {"question": tidy_question(q), "options": _phrases(options), "correct_index": correct,
            "explanation": tidy_sentence(value.get("explanation"))}


def clean_word(data: dict) -> dict:
    out: dict[str, Any] = {k: _text(data.get(k)) for k in WORD_TEXT}
    out["part_of_speech"] = out["part_of_speech"].lower()
    for k in WORD_SENTENCE_TEXT:
        out[k] = tidy_sentence(out[k])
    for k in WORD_LISTS:
        out[k] = _line_items(data.get(k))
        out[k] = _sentences(out[k]) if k in WORD_SENTENCE_LISTS else _phrases(out[k])
    out["grammar_forms"] = _forms(data.get("grammar_forms"))
    out["quick_poll"] = clean_poll(data.get("quick_poll"))
    if not out["spelling"] and out["word"]:
        out["spelling"] = spell_out(out["word"])
    return out


def clean_idiom(data: dict) -> dict:
    out: dict[str, Any] = {k: _text(data.get(k)) for k in IDIOM_TEXT}
    out["register"] = out["register"].lower()
    out["idiom"] = tidy_phrase(out["idiom"])
    for k in IDIOM_SENTENCE_TEXT:
        out[k] = tidy_sentence(out[k])
    for k in IDIOM_LISTS:
        out[k] = _line_items(data.get(k))
        out[k] = _sentences(out[k]) if k in IDIOM_SENTENCE_LISTS else _phrases(out[k])
    return out


def spell_out(word: str) -> str:
    """'eloquent' -> 'E-L-O-Q-U-E-N-T' (letters only; spaces and hyphens in the word are kept as a gap)."""
    return "-".join("\u00b7" if c in " -" else c.upper() for c in word.strip() if c.isalpha() or c in " -")


# ------------------------------------------------------------------ checking
@dataclass
class Report:
    blocking: list[str] = field(default_factory=list)
    uncertain: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def can_be_approved_by_an_admin(self) -> bool:
        return not self.blocking

    def as_dict(self) -> dict:
        return {"blocking": self.blocking, "uncertain": self.uncertain, "warnings": self.warnings}


def _stem(word: str) -> str:
    w = norm_key(word)
    return w[: max(4, len(w) - 3)] if len(w) > 4 else w


def _uses_word(example: str, word: str, forms: dict[str, str]) -> bool:
    toks = set(norm_key(example).split())
    wanted = {norm_key(word)} | {norm_key(v) for v in forms.values()}
    wanted |= {t for v in forms.values() for t in norm_key(v).split()}
    if toks & {w for w in wanted if w}:
        return True
    stem = _stem(word)
    return any(t.startswith(stem) for t in toks) if len(stem) >= 3 else False


_IPA_OK = re.compile(r"^[/\[]?[a-z\u00e6\u00f0\u014b\u0153\u00f8\u03b8\u0250-\u02ff\u0300-\u036f\u1d00-\u1dbf\u02c8\u02cc.\- ()\u203f]+[/\]]?$")


def check_ipa(ipa: str) -> str | None:
    """None when it looks like British IPA, else a short reason. Only a prompt for a person: never blocking."""
    if not ipa:
        return "no IPA given"
    if len(ipa) > 80:
        return "IPA is far too long"
    if re.search(r"[0-9]", ipa) or re.search(r"[A-Z]", ipa):
        return "IPA contains digits or capital letters, which look like a respelling rather than IPA"
    if not _IPA_OK.match(ipa.strip()):
        return "IPA contains characters that are not IPA symbols"
    if ipa.count("/") == 1 or ipa.count("[") != ipa.count("]"):
        return "IPA has unbalanced slashes or brackets"
    return None


def check_spelling_uk(texts: list[str]) -> list[str]:
    hits: dict[str, str] = {}
    for t in texts:
        for tok in re.findall(r"[A-Za-z']+", t):
            low = tok.lower().strip("'")
            if low in US_SPELLINGS and low not in US_AMBIGUOUS and low not in hits:
                hits[low] = US_SPELLINGS[low]
    return [f"American spelling '{us}' (British: '{uk}')" for us, uk in sorted(hits.items())]


def check_poll(poll: dict | None) -> list[str]:
    if not poll:
        return ["the quick poll is missing"]
    errs: list[str] = []
    q, opts, c, ex = poll.get("question", ""), poll.get("options", []), poll.get("correct_index"), poll.get("explanation", "")
    if not q:
        errs.append("the quick poll has no question")
    elif len(q) > POLL_QUESTION_MAX:
        errs.append(f"the poll question is {len(q)} characters; Telegram allows {POLL_QUESTION_MAX}")
    if not 2 <= len(opts) <= 10:
        errs.append("the poll needs between 2 and 10 options")
    if any(len(o) > POLL_OPTION_MAX for o in opts):
        errs.append(f"a poll option is longer than {POLL_OPTION_MAX} characters")
    if len({o.lower() for o in opts}) != len(opts):
        errs.append("two poll options are the same")
    if c is None or not isinstance(c, int) or not 0 <= c < len(opts):
        errs.append("the poll does not say which option is correct")
    if len(ex) > POLL_EXPLANATION_MAX:
        errs.append(f"the poll explanation is {len(ex)} characters; Telegram allows {POLL_EXPLANATION_MAX}")
    return errs


def _size_checks(r: Report, texts: dict[str, str], lists: dict[str, list[str]]) -> None:
    for name, t in texts.items():
        if len(t) > MAX_TEXT:
            r.blocking.append(f"{name} is {len(t)} characters; the limit is {MAX_TEXT}")
    for name, items in lists.items():
        if len(items) > MAX_LIST:
            r.blocking.append(f"{name} has {len(items)} items; the limit is {MAX_LIST}")
        if any(len(i) > MAX_ITEM for i in items):
            r.blocking.append(f"an item in {name} is longer than {MAX_ITEM} characters")


def _placeholders(r: Report, everything: list[str]) -> None:
    if any(_PLACEHOLDER.search(t) for t in everything):
        r.blocking.append("placeholder text (TODO, TBD, lorem ipsum...) is still in the content")


def check_word(w: dict, audio_present: bool = False) -> Report:
    w = clean_word(w)
    r = Report()
    required = (("word", "the word"), ("ipa", "the IPA"), ("part_of_speech", "the part of speech"), ("definition", "the definition"),
                ("simple_definition", "the simple-English definition"), ("usage_context", "the usage notes"))
    for key, label in required:
        if not w[key]:
            r.blocking.append(f"{label} is missing")
    if len(w["word"]) > 60:
        r.blocking.append("the word is longer than 60 characters")
    if len(w["examples"]) < 2:
        r.blocking.append("at least two examples are needed")
    if not w["common_mistakes"]:
        r.blocking.append("at least one common mistake is needed")
    if w["part_of_speech"] and w["part_of_speech"] not in KNOWN_POS:
        r.uncertain.append(f"part of speech '{w['part_of_speech']}' is not one of the usual classes")
    needed = FORMS_BY_POS.get(w["part_of_speech"])
    if needed:
        missing = [k for k in needed if k not in w["grammar_forms"]]
        if missing:
            r.blocking.append(f"grammar forms missing for a {w['part_of_speech']}: {', '.join(missing)} (write 'not used' if a form does not exist)")
    elif not w["grammar_forms"]:
        r.blocking.append("grammar forms are missing (write the relevant forms, or 'invariable')")
    r.blocking += check_poll(w["quick_poll"])
    _size_checks(r, {k: w[k] for k in WORD_TEXT}, {k: w[k] for k in WORD_LISTS})
    everything = [w[k] for k in WORD_TEXT] + [i for k in WORD_LISTS for i in w[k]] + list(w["grammar_forms"].values())
    _placeholders(r, everything)

    problem = check_ipa(w["ipa"]) if w["ipa"] else None
    if problem:
        r.uncertain.append(problem)
    for i, ex in enumerate(w["examples"], 1):
        if w["word"] and not _uses_word(ex, w["word"], w["grammar_forms"]):
            r.uncertain.append(f"example {i} does not appear to use the word or one of its forms")
    r.uncertain += check_spelling_uk([w["word"]] + [t for k in WORD_TEXT if k != "word" for t in [w[k]]]
                                     + [i for k in WORD_LISTS for i in w[k]] + list(w["grammar_forms"].values()))
    if not w["synonyms"]:
        r.warnings.append("no synonyms given")
    if not w["antonyms"]:
        r.warnings.append("no antonyms given")
    if not w["confusable_words"]:
        r.warnings.append("no confusable words given")
    if not w["formal_informal_notes"]:
        r.warnings.append("no formal or informal note given")
    if not audio_present:
        r.warnings.append("no audio: the post will go out without it")
    return r


def check_idiom(d: dict) -> Report:
    d = clean_idiom(d)
    r = Report()
    for key, label in (("idiom", "the idiom"), ("meaning", "the meaning"), ("simple_explanation", "the simple explanation"),
                       ("context", "the context"), ("when_not_to_use", "the 'when not to use it' note")):
        if not d[key]:
            r.blocking.append(f"{label} is missing")
    if len(d["idiom"]) > 100:
        r.blocking.append("the idiom is longer than 100 characters")
    if not d["situations"]:
        r.blocking.append("at least one situation is needed")
    if len(d["examples"]) < 2:
        r.blocking.append("at least two examples are needed")
    if not d["common_mistakes"]:
        r.blocking.append("at least one common mistake is needed")
    if d["register"] not in REGISTERS:
        r.blocking.append("the register must be formal, informal, conversational or context-specific")
    _size_checks(r, {k: d[k] for k in IDIOM_TEXT}, {k: d[k] for k in IDIOM_LISTS})
    _placeholders(r, [d[k] for k in IDIOM_TEXT] + [i for k in IDIOM_LISTS for i in d[k]])

    core = [_stem(t) for t in norm_key(d["idiom"], "idiom").split() if len(t) >= 3 and t not in _STOP]
    if core:
        for i, ex in enumerate(d["examples"], 1):
            toks = norm_key(ex).split()
            hit = sum(1 for c in core if any(t.startswith(c) for t in toks))
            if hit * 2 < len(core):
                r.uncertain.append(f"example {i} does not appear to use the idiom")
    r.uncertain += check_spelling_uk([d[k] for k in IDIOM_TEXT] + [i for k in IDIOM_LISTS for i in d[k]])
    if not d["similar_idioms"]:
        r.warnings.append("no similar idioms given")
    return r


# ------------------------------------------------------------------ validation source and the status decision
VERIFIED_FIELDS = {"word": ("definition", "ipa", "grammar_forms", "examples"), "idiom": ("meaning", "examples"),
                   "sound": ("ipa", "production", "example_words_by_position")}      # Phase 6
NO_SOURCE_REASON = ("No validation source is configured (open item in the build document), so the definition, IPA, word forms "
                    "and examples could not be checked. An admin must check this item and approve it.")


@dataclass(frozen=True)
class Verdict:
    """What a validation source said. source=None means no source is configured. checked maps a field to
    'match', 'mismatch' or 'unknown'."""
    source: str | None = None
    checked: dict[str, str] = field(default_factory=dict)
    notes: tuple[str, ...] = ()


NO_SOURCE = Verdict()


def decide(kind: str, report: Report, verdict: Verdict | None, generator_uncertain: list[str] | None = None) -> tuple[str, list[str]]:
    """('approved', []) or ('flagged', reasons). Nothing uncertain is ever approved here."""
    reasons: list[str] = [f"must fix: {b}" for b in report.blocking]
    reasons += [f"check: {u}" for u in report.uncertain]
    reasons += [f"the generator was not sure about {g}" for g in (generator_uncertain or [])]
    verdict = verdict or NO_SOURCE
    if verdict.source is None:
        reasons.append(NO_SOURCE_REASON)
    else:
        for f_ in VERIFIED_FIELDS[kind]:
            state = verdict.checked.get(f_, "unknown")
            if state == "mismatch":
                reasons.append(f"{verdict.source} disagrees about the {f_.replace('_', ' ')}")
            elif state != "match":
                reasons.append(f"{verdict.source} could not confirm the {f_.replace('_', ' ')}")
        reasons += [f"{verdict.source}: {n}" for n in verdict.notes]
    return ("flagged", reasons) if reasons else ("approved", [])


# ------------------------------------------------------------------ dashboard form <-> stored shape
def to_form(kind: str, content: dict) -> dict[str, str]:
    """Stored content -> the strings a form shows: lists as one item per line, forms as 'label: value' lines, the poll as
    four plain fields."""
    if kind == "sound":                                                  # Phase 6
        from app.cm import sound_content as sc
        return sc.to_form(content)
    c = clean_word(content) if kind == "word" else clean_idiom(content)
    out: dict[str, str] = {}
    for k, v in c.items():
        if k == "grammar_forms":
            out[k] = "\n".join(f"{a}: {b}" for a, b in v.items())
        elif k == "quick_poll":
            p = v or {}
            out.update(poll_question=p.get("question", ""), poll_options="\n".join(p.get("options", [])),
                       poll_correct="" if p.get("correct_index") is None else str(p["correct_index"] + 1),
                       poll_explanation=p.get("explanation", ""))
        elif isinstance(v, list):
            out[k] = "\n".join(v)
        else:
            out[k] = v
    return out


def from_form(kind: str, form: dict[str, str]) -> dict:
    """What an admin submitted -> content ready for clean_word / clean_idiom. The poll's correct option is typed as 1, 2, 3."""
    if kind == "sound":                                                  # Phase 6 (raises ValueError for invalid JSON, so the form can say so)
        from app.cm import sound_content as sc
        return sc.from_form(form)
    data: dict[str, Any] = {k: form.get(k, "") for k in (WORD_TEXT + WORD_LISTS + ("grammar_forms",) if kind == "word" else IDIOM_TEXT + IDIOM_LISTS)}
    if kind == "word":
        raw = str(form.get("poll_correct", "")).strip()
        data["quick_poll"] = {"question": form.get("poll_question", ""), "options": form.get("poll_options", ""),
                              "correct_index": int(raw) - 1 if raw.isdigit() and int(raw) >= 1 else None,
                              "explanation": form.get("poll_explanation", "")}
    return data


def head_of(kind: str, content: dict) -> str:
    return content["word"] if kind == "word" else content["name"] if kind == "sound" else content["idiom"]


# ------------------------------------------------------------------ one door for every kind (Phase 6 added "sound")
def clean(kind: str, data: dict) -> dict:
    if kind == "sound":
        from app.cm import sound_content as sc
        return sc.clean_sound(data)
    return clean_word(data) if kind == "word" else clean_idiom(data)


def check(kind: str, content: dict, audio_present: bool = False) -> Report:
    if kind == "sound":
        from app.cm import sound_content as sc
        return sc.check_sound(content, audio_present)
    return check_word(content, audio_present) if kind == "word" else check_idiom(content)


def key_of(kind: str, cleaned: dict) -> str:
    """The repetition key of a cleaned item. A sound is identified by its IPA (letters and digits would empty it)."""
    if kind == "sound":
        from app.cm import sound_content as sc
        return sc.sound_key(cleaned["ipa"], cleaned["name"])
    return norm_key(head_of(kind, cleaned), kind)


def audio_of(kind: str, content: dict, audio_file_id: str | None = None) -> str | None:
    """The audio an item posts with: a word's own file, a sound's main audio (its example words have theirs inside the content)."""
    if kind == "sound":
        from app.cm import sound_content as sc
        return sc.main_audio(content)
    return audio_file_id or None
