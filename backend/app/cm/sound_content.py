"""Phase 6 content rules for Sound of the Day. Pure: standard library only (plus the Phase 1, 3 and 4 pure modules).

One sound is taught twice from the same record:
  1. in the CHANNEL as a staged post of six parts with audio (sound_posts.py, run by the Phase 1 pipeline);
  2. in the GROUP as an interactive lesson on the Phase 3 engine (`to_lesson` turns the record into a lesson that the Phase 4 rules accept).

Like Phase 1 this module does three jobs: clean what an admin types or a generator returns (`clean_sound`), check it (`check_sound`:
blocking / uncertain / warnings, the same Report as words and idioms) and build the lesson (`to_lesson`). Nothing here is American English:
the sound is the British pronunciation (RP style) and the checks flag American spellings.
"""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

from app.cm import channel_content as cc
from app.cm import class_rules as K
from app.cm import session_rules as R
from app.cm.session_rules import esc

KINDS_OF_SOUND = ("vowel", "consonant")
POSITIONS = ("initial", "medial", "final")
POSITION_LABELS = {"initial": "at the start", "medial": "in the middle", "final": "at the end"}
VOICING = ("voiced", "voiceless")

SOUND_TEXT = ("name", "ipa", "kind", "voicing", "production", "tongue", "lips", "teeth", "airflow", "differences")
SOUND_SENTENCE_TEXT = ("production", "tongue", "lips", "teeth", "airflow", "differences")
SOUND_LISTS = ("confusable_sounds", "common_errors")
SOUND_SENTENCE_LISTS = ("common_errors",)

# The four ideas a sound lesson teaches. `key` is what an exercise names; `label` is shown to learners and, with the IPA in front,
# is the name the concept is tracked under (so a weak result for /θ/ never mixes with a weak result for /s/).
CONCEPTS = (("making", "how it is made"), ("words", "words with the sound"), ("contrast", "telling it apart"), ("errors", "common errors"))
CONCEPT_KEYS = tuple(k for k, _ in CONCEPTS)

MIN_EXAMPLE_WORDS, MIN_ASSESSMENT = 3, 3
MAX_EXAMPLE_WORDS_PER_POSITION = 8
MAX_AUDIO_PIECES = 12                      # audio messages in one channel post (keeps a post inside Telegram's rate limits)
MAX_TEXT, MAX_ITEM, MAX_LIST = cc.MAX_TEXT, cc.MAX_ITEM, cc.MAX_LIST


# ------------------------------------------------------------------ identity
def sound_key(ipa: str, name: str = "") -> str:
    """What the repetition check compares. The IPA is the identity of a sound, so /θ/ and /ð/ are different sounds although the
    ordinary letters-and-digits key of Phase 1 would empty both. Slashes, brackets, spaces and stress marks do not matter."""
    s = unicodedata.normalize("NFC", str(ipa or "")).strip()
    s = re.sub(r"[/\[\]()\s\u02c8\u02cc.\-]+", "", s)
    return s or cc.norm_key(name)


def ipa_slashes(ipa: str) -> str:
    s = (ipa or "").strip()
    return s if s.startswith(("/", "[")) else f"/{s}/" if s else ""


# ------------------------------------------------------------------ cleaning
def _json_or(value: Any, what: str) -> Any:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except ValueError as exc:
            raise ValueError(f"{what} is not valid JSON ({exc.msg} at line {exc.lineno}).") from None
    return value


def _words(value: Any) -> list[str]:
    """'think, thin' or one per line or a list -> a de-duplicated list of entries ('think /θɪŋk/' stays one entry)."""
    if value is None:
        return []
    raw = value if isinstance(value, (list, tuple)) else re.split(r"[\n;]|,(?![^/]*/)", str(value))
    out, seen = [], set()
    for item in raw:
        s = cc._text(item).strip(" ,")
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out


def _by_position(value: Any) -> dict[str, list[str]]:
    if isinstance(value, str):
        pairs = []
        for line in value.replace("\r\n", "\n").split("\n"):
            if ":" in line:
                k, v = line.split(":", 1)
                pairs.append((k, v))
        value = dict(pairs)
    out: dict[str, list[str]] = {}
    for pos in POSITIONS:
        words = _words((value or {}).get(pos)) if isinstance(value, dict) else []
        out[pos] = words[:MAX_EXAMPLE_WORDS_PER_POSITION + 4]
    return out


def _audio_map(value: Any) -> dict[str, str]:
    if isinstance(value, str):
        pairs = []
        for line in value.replace("\r\n", "\n").split("\n"):
            if ":" in line:
                k, v = line.split(":", 1)
                pairs.append((k, v))
        value = dict(pairs)
    if not isinstance(value, dict):
        return {}
    out = {}
    for k, v in value.items():
        k, v = cc._text(k).strip().lower(), cc._text(v)
        if k and v:
            out[k] = v[:400]
    return out


def _dict_list(value: Any, what: str) -> list[dict]:
    value = _json_or(value, what)
    if value in (None, ""):
        return []
    if not isinstance(value, list) or any(not isinstance(x, dict) for x in value):
        raise ValueError(f"{what} must be a list of objects.")
    return [dict(x) for x in value]


def clean_sound(data: dict) -> dict:
    out: dict[str, Any] = {k: cc._text(data.get(k)) for k in SOUND_TEXT}
    out["kind"], out["voicing"] = out["kind"].lower(), out["voicing"].lower()
    out["name"] = cc.tidy_phrase(out["name"])
    for k in SOUND_SENTENCE_TEXT:
        out[k] = cc.tidy_sentence(out[k])
    for k in SOUND_LISTS:
        items = cc._line_items(data.get(k))
        out[k] = cc._sentences(items) if k in SOUND_SENTENCE_LISTS else cc._phrases(items)
    out["example_words_by_position"] = _by_position(data.get("example_words_by_position"))
    out["audio_file_ids"] = _audio_map(data.get("audio_file_ids"))
    out["exercises"] = _dict_list(data.get("exercises"), "The exercises")
    out["assessment_questions"] = _dict_list(data.get("assessment_questions"), "The assessment questions")
    return out


def all_example_words(c: dict) -> list[tuple[str, str]]:
    """[(position, entry)] in the order learners meet them."""
    return [(pos, w) for pos in POSITIONS for w in c["example_words_by_position"].get(pos, [])]


def word_of(entry: str) -> str:
    """'think /θɪŋk/' -> 'think' (the audio map is keyed by the word)."""
    return re.split(r"\s*[/\[(]", entry.strip(), maxsplit=1)[0].strip().lower()


def main_audio(c: dict) -> str | None:
    return (c.get("audio_file_ids") or {}).get("sound") or None


def word_audio(c: dict) -> list[tuple[str, str]]:
    """[(entry, audio)] for the example words that have audio, in lesson order (at most MAX_AUDIO_PIECES - 1)."""
    ids = c.get("audio_file_ids") or {}
    out = [(w, ids[word_of(w)]) for _p, w in all_example_words(c) if word_of(w) in ids]
    return out[:MAX_AUDIO_PIECES - 1]


# ------------------------------------------------------------------ checking
def _exercise_questions(c: dict, key: str) -> list[dict]:
    return [q for ex in c["exercises"] if str(ex.get("concept", "")).strip().lower() == key for q in (ex.get("questions") or [])]


def taught_concepts(c: dict) -> list[str]:
    """The concept keys this sound teaches: making and words always; contrast with something to contrast; errors with something to correct."""
    keys = ["making", "words"]
    if c["confusable_sounds"] or c["differences"]:
        keys.append("contrast")
    if c["common_errors"]:
        keys.append("errors")
    return keys


def concept_name(c: dict, key: str) -> str:
    label = dict(CONCEPTS)[key]
    return f"{ipa_slashes(c['ipa'])} {label}"[:R.CONCEPT_MAX]


def check_sound(c: dict, audio_present: bool | None = None) -> cc.Report:
    """audio_present is accepted for the shared signature with check_word; for a sound the audio is inside the content."""
    c = clean_sound(c)
    r = cc.Report()
    for key, label in (("name", "the name"), ("ipa", "the IPA"), ("production", "how the sound is made")):
        if not c[key]:
            r.blocking.append(f"{label} is missing")
    if len(c["name"]) > 60:
        r.blocking.append("the name is longer than 60 characters")
    if c["kind"] not in KINDS_OF_SOUND:
        r.blocking.append("the kind must be vowel or consonant")
    if c["kind"] == "consonant" and c["voicing"] not in VOICING:
        r.blocking.append("a consonant must say whether it is voiced or voiceless")
    elif c["voicing"] and c["voicing"] not in VOICING:
        r.blocking.append("voicing must be voiced or voiceless")
    words = all_example_words(c)
    if len(words) < MIN_EXAMPLE_WORDS:
        r.blocking.append(f"at least {MIN_EXAMPLE_WORDS} example words are needed (a sound can be missing from a position, but not from the whole list)")
    for pos in POSITIONS:
        if len(c["example_words_by_position"][pos]) > MAX_EXAMPLE_WORDS_PER_POSITION:
            r.blocking.append(f"more than {MAX_EXAMPLE_WORDS_PER_POSITION} example words {POSITION_LABELS[pos]}")
    # exercises: every idea the lesson teaches needs at least one question, or the engine would have nothing to ask
    seen_keys = set()
    for n, ex in enumerate(c["exercises"], 1):
        key = str(ex.get("concept", "")).strip().lower()
        if key not in CONCEPT_KEYS:
            r.blocking.append(f"exercise {n}: concept must be one of {', '.join(CONCEPT_KEYS)}")
            continue
        seen_keys.add(key)
        if not isinstance(ex.get("questions"), list) or not ex["questions"]:
            r.blocking.append(f"exercise {n} has no questions")
            continue
        for qn, q in enumerate(ex["questions"], 1):
            try:
                R.validate_question(q, f"Exercise {n}, question {qn}")
            except ValueError as exc:
                r.blocking.append(str(exc).rstrip("."))
    for key in taught_concepts(c):
        qs = _exercise_questions(c, key)
        if not qs:
            r.blocking.append(f"the idea '{dict(CONCEPTS)[key]}' needs at least one exercise question (concept: {key})")
        elif len(qs) > R.MAX_QUESTIONS_PER_CONCEPT:
            r.blocking.append(f"the idea '{dict(CONCEPTS)[key]}' has {len(qs)} exercise questions; the limit is {R.MAX_QUESTIONS_PER_CONCEPT}")
    for key in seen_keys - set(taught_concepts(c)):
        r.warnings.append(f"exercises for '{dict(CONCEPTS)[key]}' are not used: the sound has nothing under that idea (add confusable sounds or common errors)")
    # assessment
    if len(c["assessment_questions"]) < MIN_ASSESSMENT:
        r.blocking.append(f"at least {MIN_ASSESSMENT} assessment questions are needed")
    elif len(c["assessment_questions"]) > K.ASSESSMENT_MAX:
        r.blocking.append(f"the assessment has more than {K.ASSESSMENT_MAX} questions")
    for n, q in enumerate(c["assessment_questions"], 1):
        where = f"Assessment question {n}"
        try:
            R.validate_question(q, where)
        except ValueError as exc:
            r.blocking.append(str(exc).rstrip("."))
            continue
        if str(q.get("concept", "")).strip().lower() not in taught_concepts(c):
            r.blocking.append(f"{where}: concept must be one of {', '.join(taught_concepts(c))}")
    cc._size_checks(r, {k: c[k] for k in SOUND_TEXT}, {k: c[k] for k in SOUND_LISTS})
    cc._placeholders(r, [c[k] for k in SOUND_TEXT] + [i for k in SOUND_LISTS for i in c[k]] + [w for _p, w in words])
    problem = cc.check_ipa(c["ipa"]) if c["ipa"] else None
    if problem:
        r.uncertain.append(problem)
    r.uncertain += cc.check_spelling_uk([c[k] for k in SOUND_TEXT] + [i for k in SOUND_LISTS for i in c[k]] + [w for _p, w in words])
    if c["kind"] == "consonant" and not (c["tongue"] or c["lips"] or c["teeth"]):
        r.uncertain.append("no tongue, lip or teeth position is given for a consonant")
    if not main_audio(c):
        r.warnings.append("no audio for the sound itself: the post and the lesson will go out without it")
    missing = [w for _p, w in words if word_of(w) not in c["audio_file_ids"]]
    if words and missing:
        r.warnings.append(f"{len(missing)} of {len(words)} example words have no audio")
    if not c["confusable_sounds"]:
        r.warnings.append("no confusable sounds given, so the lesson has no 'telling it apart' idea")
    if not c["common_errors"]:
        r.warnings.append("no common errors given, so the lesson has no 'common errors' idea")
    return r


# ------------------------------------------------------------------ the group lesson
def _bold(label: str, value: str) -> str:
    return f"<b>{esc(label)}</b> {esc(value)}"


def _making_text(c: dict) -> str:
    kind = c["kind"] + (f", {c['voicing']}" if c["voicing"] else "")
    lines = [f"{esc(c['name'])} {esc(ipa_slashes(c['ipa']))} is a {esc(kind)} sound.", esc(c["production"])]
    for label, key in (("Tongue:", "tongue"), ("Lips:", "lips"), ("Teeth:", "teeth"), ("Airflow:", "airflow")):
        if c[key]:
            lines.append(_bold(label, c[key]))
    return "\n".join(lines)


def _words_text(c: dict) -> str:
    lines = ["Listen, then say each word aloud. Notice where the sound comes in the word."]
    for pos in POSITIONS:
        ws = c["example_words_by_position"][pos][:MAX_EXAMPLE_WORDS_PER_POSITION]
        if ws:
            lines.append(_bold(POSITION_LABELS[pos].capitalize() + ":", ", ".join(ws)))
    return "\n".join(lines)


def _reteach_entries(c: dict, key: str, facts: list[str], examples: list[str], confusions: list[str]) -> list[dict]:
    """Up to three re-explanations, each in different words from the first teaching: slower and simpler, then by contrast, then a tip."""
    base = [f for f in facts if f][:3]
    ex = [e[:R.EXAMPLE_MAX] for e in examples][:3]
    conf = [x[:R.EXAMPLE_MAX] for x in confusions][:2]
    out = [{"explanation": esc("Let us go slowly. " + (base[0] if base else f"Listen again to {c['name']} {ipa_slashes(c['ipa'])}.")), "examples": ex, "confusions": conf}]
    out.append({"explanation": esc((base[1] if len(base) > 1 else "Say the sound on its own first, then in a word.")), "examples": ex[::-1], "confusions": conf})
    out.append({"explanation": esc("Try this: say the sound ten times on its own, then say each example word slowly, then at normal speed."
                                    + (" " + base[2] if len(base) > 2 else "")), "examples": ex, "confusions": []})
    return out


def _concept(c: dict, key: str) -> dict:
    words = [w for _p, w in all_example_words(c)]
    audio_ids = c["audio_file_ids"]
    name = concept_name(c, key)
    if key == "making":
        expl, examples, confusions = _making_text(c), words[:3], []
        facts = [c["production"], c["tongue"], c["airflow"]]
        audio = [{"audio": audio_ids["sound"], "caption": f"{c['name']} {ipa_slashes(c['ipa'])}"}] if audio_ids.get("sound") else []
    elif key == "words":
        expl, examples, confusions = _words_text(c), words[:MAX_EXAMPLE_WORDS_PER_POSITION], []
        facts = ["Hear the sound in each word.", "Say each word slowly, and listen for the sound."]
        audio = [{"audio": a, "caption": w} for w, a in word_audio(c)][:6]
    elif key == "contrast":
        expl = (esc(c["differences"]) if c["differences"] else "Listen for the difference between these sounds.")
        examples, confusions = c["confusable_sounds"][:R.MAX_EXAMPLES], []
        facts = [c["differences"], c["confusable_sounds"][0] if c["confusable_sounds"] else ""]
        audio = []
    else:
        expl = "These are the mistakes learners make most often with this sound."
        examples, confusions = [], c["common_errors"][:R.MAX_CONFUSIONS]
        facts = list(c["common_errors"])
        audio = []
    qs = [R.validate_question(q, f"Exercise question for '{name}'") for q in _exercise_questions(c, key)]
    ex_with_instruction = next((ex for ex in c["exercises"] if str(ex.get("concept", "")).strip().lower() == key and ex.get("instructions")), None)
    if ex_with_instruction:
        expl += "\n\n<b>Try it:</b> " + esc(cc._text(ex_with_instruction["instructions"]))
    concept = {"name": name, "explanation": expl, "examples": [x[:R.EXAMPLE_MAX] for x in examples][:R.MAX_EXAMPLES],
               "confusions": confusions, "reteach": _reteach_entries(c, key, facts, words, c["common_errors"]), "questions": qs}
    return concept, audio


SECTION_TITLES = {"making": "Making the sound", "words": "Hearing it in words", "contrast": "Telling it apart", "errors": "Common errors"}


def to_lesson(content: dict) -> dict:
    """A Phase 4 lesson built from the sound, already validated by class_rules.validate_lesson, with the audio of each idea attached
    after validation (validate_plan keeps only the keys it knows). Raises ValueError with an admin-readable message."""
    c = clean_sound(content)
    report = check_sound(c)
    if report.blocking:
        raise ValueError("The sound cannot be taught yet: " + "; ".join(report.blocking[:3]) + ".")
    sections, audio_by_concept = [], {}
    for key in taught_concepts(c):
        concept, audio = _concept(c, key)
        sections.append({"title": SECTION_TITLES[key], "concepts": [concept]})
        if audio:
            audio_by_concept[R.norm_concept(concept["name"])] = audio
    ipa = ipa_slashes(c["ipa"])
    objectives = [f"Hear and say {ipa} clearly", f"Find {ipa} in words"]
    if "contrast" in taught_concepts(c):
        objectives.append(f"Tell {ipa} apart from sounds that are easy to mix up with it")
    if "errors" in taught_concepts(c):
        objectives.append("Avoid the most common mistakes")
    assessment = []
    for q in c["assessment_questions"]:
        assessment.append({**{k: q.get(k) for k in ("type", "text", "options", "correct", "explanation")}, "concept": concept_name(c, str(q["concept"]).strip().lower())})
    raw = {"topic": f"Sound of the Day: {c['name']} {ipa}"[:R.TITLE_MAX],
           "intro": f"Today's sound is {c['name']} {ipa}, a {c['kind']} sound in British English. We will see how it is made, hear it in words and practise it.",
           "objectives": objectives, "understand": [f"How {ipa} is made", f"Where {ipa} comes in words"], "sections": sections, "assessment": assessment}
    lesson = K.validate_lesson(raw)
    for sec in lesson["sections"]:
        for con in sec["concepts"]:
            if R.norm_concept(con["name"]) in audio_by_concept:
                con["audio"] = audio_by_concept[R.norm_concept(con["name"])]
    lesson["practice"] = []
    return lesson


# ------------------------------------------------------------------ dashboard form <-> stored shape
def to_form(content: dict) -> dict[str, str]:
    c = clean_sound(content)
    out: dict[str, str] = {k: c[k] for k in SOUND_TEXT if k != "kind"}
    out["sound_kind"] = c["kind"]                      # 'kind' is already the name of the page's own form field (word | idiom | sound)
    for k in SOUND_LISTS:
        out[k] = "\n".join(c[k])
    out["example_words_by_position"] = "\n".join(f"{pos}: {', '.join(ws)}" for pos, ws in c["example_words_by_position"].items() if ws)
    out["audio_file_ids"] = "\n".join(f"{k}: {v}" for k, v in c["audio_file_ids"].items())
    out["exercises"] = json.dumps(c["exercises"], indent=2, ensure_ascii=False) if c["exercises"] else ""
    out["assessment_questions"] = json.dumps(c["assessment_questions"], indent=2, ensure_ascii=False) if c["assessment_questions"] else ""
    return out


def from_form(form: dict[str, str]) -> dict:
    data: dict[str, Any] = {k: form.get(k, "") for k in SOUND_TEXT + SOUND_LISTS + ("example_words_by_position", "audio_file_ids", "exercises", "assessment_questions")}
    data["kind"] = form.get("sound_kind", "")
    clean_sound(data)                          # raises ValueError on invalid JSON so the form shows it instead of dropping the field
    return data


def head_of(content: dict) -> str:
    return content["name"]


def label_of(content: dict) -> str:
    return f"{content['name']} {ipa_slashes(content['ipa'])}".strip()


SAMPLE_SOUND = {
    "name": "Voiceless th", "ipa": "/θ/", "kind": "consonant", "voicing": "voiceless",
    "production": "Put the tip of your tongue lightly between your teeth and blow air out gently. Your voice box does not vibrate.",
    "tongue": "The tip rests lightly between the upper and lower front teeth.", "lips": "Relaxed and slightly apart.",
    "teeth": "The tongue tip touches the edge of the upper front teeth.", "airflow": "A soft stream of air passes over the tongue.",
    "example_words_by_position": {"initial": ["think", "thin", "thumb"], "medial": ["method", "healthy"], "final": ["bath", "tooth"]},
    "confusable_sounds": ["/s/: the tongue stays behind the teeth, so think sounds like sink", "/t/: the tongue stops the air, so thin sounds like tin"],
    "differences": "For /θ/ the air keeps flowing over the tongue tip. For /s/ it flows behind the teeth and for /t/ it stops completely.",
    "common_errors": ["Saying /s/ instead of /θ/ (sink for think).", "Saying /t/ instead of /θ/ (tin for thin).", "Saying /f/ instead of /θ/ (free for three)."],
    "audio_file_ids": {},
    "exercises": [
        {"concept": "making", "title": "Place the tongue", "instructions": "Say the sound slowly and feel the tongue tip.",
         "questions": [{"type": "multiple_choice", "text": "Where is the tongue tip when you say /θ/?", "options": ["Between the teeth", "Behind the lower teeth", "Curled back"],
                         "correct": "Between the teeth", "explanation": "The tip rests lightly between the teeth."},
                        {"type": "true_or_false", "text": "Your voice box vibrates for /θ/.", "correct": "False", "explanation": "/θ/ is voiceless."}]},
        {"concept": "words", "title": "Spot the sound", "instructions": "Say each word and listen for the sound.",
         "questions": [{"type": "word_identification", "text": "Which word starts with /θ/?", "options": ["think", "sink", "tin"], "correct": "think", "explanation": "Think starts with /θ/."},
                        {"type": "word_identification", "text": "Which word ends with /θ/?", "options": ["bath", "bass", "bat"], "correct": "bath", "explanation": "Bath ends with /θ/."}]},
        {"concept": "contrast", "title": "Which one did you hear?", "instructions": "Listen for the airflow.",
         "questions": [{"type": "multiple_choice", "text": "Which word has the same first sound as thin?", "options": ["thumb", "tin", "sin"], "correct": "thumb", "explanation": "Thin and thumb both start with /θ/."}]},
        {"concept": "errors", "title": "Mend the mistake", "instructions": "Choose the word that has the right sound.",
         "questions": [{"type": "vocabulary", "text": "A learner says 'sink' but means the thing you do with your brain. Which word is meant?", "options": ["think", "sink", "link"],
                         "correct": "think", "explanation": "The learner used /s/ instead of /θ/."}]}],
    "assessment_questions": [
        {"concept": "making", "type": "true_or_false", "text": "/θ/ is voiceless.", "correct": "True", "explanation": "The voice box does not vibrate."},
        {"concept": "words", "type": "multiple_choice", "text": "Which word contains /θ/?", "options": ["method", "message", "mat"], "correct": "method", "explanation": "Method has /θ/ in the middle."},
        {"concept": "contrast", "type": "multiple_choice", "text": "Which sound stops the air completely?", "options": ["/t/", "/θ/", "/s/"], "correct": "/t/", "explanation": "For /t/ the air stops."}],
}
