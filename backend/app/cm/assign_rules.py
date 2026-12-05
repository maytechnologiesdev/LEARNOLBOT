"""Phase 5 rules: take-away assignments and the next-day review. Pure: standard library only.

The order of steps is in assign_flow.py and the SQL is in assign_store.py. Everything that can be decided without Telegram or a database is
decided here, so the document's Phase 5 rules can be tested one by one:

  - what a question must contain, and how an answer is marked by its marking rule                       validate_question, mark
  - how many questions an assignment has (the size table) and which concepts they target                size_for, concept_weights, allocate, build_set
  - what the review finds: per question, per concept, per learner, and the concepts to revise            analyse
  - what learners and the group read, in British English, never naming a learner next to a mistake      the *_text functions
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime  # noqa: F401  (kept for type hints in callers)

from app.cm import session_rules as R
from app.cm.session_rules import esc

# ------------------------------------------------------------------ vocabulary
ASSIGN_TYPES = ("multiple_choice", "grammar", "sentence_correction", "vocabulary", "fill_in_the_gap", "short_answer", "sentence_construction",
                "word_identification", "true_or_false")
TYPE_LABELS = {**R.QUESTION_TYPE_LABELS, "short_answer": "Short answer"}
CHOICE_ONLY_TYPES = ("multiple_choice", "word_identification", "true_or_false")       # these always have options
MARKING_RULES = ("option_text", "exact", "accepted", "keywords")
RULE_LABELS = {"option_text": "the option chosen must be the correct one", "exact": "same words, capitals and punctuation",
               "accepted": "same words (capitals and the final full stop do not matter), any accepted answer", "keywords": "every required idea is present and nothing forbidden"}
ASSIGNMENT_STATUSES = ("draft", "open", "reviewed", "cancelled")
SUBMISSION_STATUSES = ("in_progress", "submitted", "reviewed")
SOURCES = ("practice", "lesson", "class", "manual")

TEXT_MAX, OPTION_MAX, MAX_OPTIONS, EXPLAIN_MAX, NOTE_MAX, EXAMPLE_MAX, MAX_EXAMPLES = 600, 100, 8, 400, 200, 200, 4
ANSWER_MAX = 300                                     # the longest answer a learner may type
PRACTICE_MAX, SET_MAX = 40, 40
MINUTES_PER_QUESTION = 1.0
DEFAULT_TABLE = [{"min_pct": 80, "questions": 5}, {"min_pct": 60, "questions": 7}, {"min_pct": 50, "questions": 10},
                 {"min_pct": 30, "questions": 12}, {"min_pct": 0, "questions": 15}]
WEIGHT_FLOOR = 5                                     # every taught concept keeps a small chance, so an all-understood class still gets variety
START_PREFIX = "asg_"
CB = "as"                                            # callback data: as:a:<question id>:<option index> | as:s:<question id>


@dataclass(frozen=True)
class AQuestion:
    id: int
    position: int
    concept: str
    type: str
    text: str
    options: tuple[str, ...]
    correct: str
    marking_rule: str
    accepted: object                                  # list[str] for exact/accepted, dict for keywords, [] for option_text
    explanation: str = ""
    wrong_notes: dict = field(default_factory=dict)
    examples: tuple[str, ...] = ()
    source: str = "practice"

    @property
    def typed(self) -> bool:
        return not self.options


# ------------------------------------------------------------------ normalising and marking
_QUOTES = {"\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2013": "-", "\u2014": "-", "\u00a0": " "}
_EDGE = " .,;:!?\"'()[]"


def _base(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    for k, v in _QUOTES.items():
        s = s.replace(k, v)
    return " ".join(s.split())


def loose(s: str) -> str:
    """For 'accepted' and 'keywords': capitals, spacing and punctuation at the edges do not matter; words and inner punctuation do."""
    return _base(s).casefold().strip(_EDGE)


def mark(q: AQuestion, answer: str | None) -> bool:
    """Whether `answer` is right under the question's marking rule. A skipped or empty answer is never right. Deterministic: no model."""
    if answer is None or not answer.strip():
        return False
    if q.marking_rule == "option_text":
        return answer == q.correct
    if q.marking_rule == "exact":
        want = [_base(q.correct)] + [_base(a) for a in (q.accepted or [])]
        return _base(answer) in want
    if q.marking_rule == "accepted":
        want = {loose(q.correct)} | {loose(a) for a in (q.accepted or [])}
        return loose(answer) in want
    if q.marking_rule == "keywords":
        spec = q.accepted if isinstance(q.accepted, dict) else {}
        text = " " + loose(answer) + " "
        pad = lambda w: re.compile(r"(?<![\w'])" + re.escape(loose(w)) + r"(?![\w'])")        # noqa: E731  a whole word or phrase, not a part of one
        for group in spec.get("all", []):
            if not any(pad(alt).search(text) for alt in group):
                return False
        return not any(pad(w).search(text) for w in spec.get("none", []))
    return False


# ------------------------------------------------------------------ validating a question
def _t(v, what: str, maximum: int, required: bool = True) -> str:
    return R._text(v, what, maximum=maximum, required=required)


def validate_question(q, where: str, *, need_concept: bool = False) -> dict:
    """One assignment question, cleaned, or ValueError with a message an admin can act on.

    Every question has an explanation, because the review must explain the answer, not only list it. A question either has OPTIONS (the learner taps one; the rule is option_text) or has none (the learner types; the rule is exact,
    accepted or keywords). multiple_choice, word_identification and true_or_false must have options. Every question has a marking rule."""
    if not isinstance(q, dict):
        raise ValueError(f"{where}: a question must be an object.")
    kind = str(q.get("type", "")).strip().lower()
    if kind not in ASSIGN_TYPES:
        raise ValueError(f"{where}: type must be one of {', '.join(ASSIGN_TYPES)}.")
    text = _t(q.get("text"), f"{where}: the question", TEXT_MAX)
    concept = _t(q.get("concept"), f"{where}: the concept", R.CONCEPT_MAX, required=need_concept)
    explanation = _t(q.get("explanation"), f"{where}: the explanation (the review explains every answer, it does not only list them)", EXPLAIN_MAX)
    opts_raw = q.get("options") or []
    if kind == "true_or_false":
        opts_raw = ["True", "False"]
    if not isinstance(opts_raw, list):
        raise ValueError(f"{where}: options must be a list.")
    options = [_t(o, f"{where}: an option", OPTION_MAX) for o in opts_raw]
    if kind in CHOICE_ONLY_TYPES and not options:
        raise ValueError(f"{where}: a {TYPE_LABELS[kind].lower()} question needs options.")
    if options:
        if not 2 <= len(options) <= MAX_OPTIONS:
            raise ValueError(f"{where}: give 2 to {MAX_OPTIONS} options.")
        if len({o.casefold() for o in options}) != len(options):
            raise ValueError(f"{where}: two options are the same.")
        raw = _t(q.get("correct"), f"{where}: the correct answer", OPTION_MAX)
        hit = [o for o in options if o.casefold() == raw.casefold()]
        if not hit:
            raise ValueError(f"{where}: the correct answer must be one of the options.")
        correct, rule, accepted = hit[0], "option_text", []
        if q.get("marking_rule") not in (None, "", "option_text"):
            raise ValueError(f"{where}: a question with options is marked by option_text.")
    else:
        rule = str(q.get("marking_rule") or "accepted").strip().lower()
        if rule not in ("exact", "accepted", "keywords"):
            raise ValueError(f"{where}: a typed question needs marking_rule exact, accepted or keywords.")
        correct = _t(q.get("correct"), f"{where}: the model answer (shown in the review)", ANSWER_MAX)
        if rule == "keywords":
            accepted = _keywords(q.get("keywords", q.get("accepted")), where)
        else:
            alts = q.get("accepted") or []
            if not isinstance(alts, list) or len(alts) > 10:
                raise ValueError(f"{where}: accepted must be a list of at most 10 other answers.")
            accepted = [a for a in dict.fromkeys(_t(x, f"{where}: an accepted answer", ANSWER_MAX) for x in alts) if _base(a) != _base(correct)]
    notes_raw = q.get("wrong_notes") or {}
    if not isinstance(notes_raw, dict) or len(notes_raw) > MAX_OPTIONS:
        raise ValueError(f"{where}: wrong_notes maps a wrong answer to why it is wrong.")
    notes = {_t(k, f"{where}: a wrong answer", OPTION_MAX): _t(v, f"{where}: a note", NOTE_MAX) for k, v in notes_raw.items()}
    ex = R._list(q.get("examples"), f"{where}: examples", maximum=MAX_EXAMPLES, item_max=EXAMPLE_MAX)
    return {"concept": concept, "type": kind, "text": text, "options": options, "correct": correct, "marking_rule": rule, "accepted": accepted,
            "explanation": explanation, "wrong_notes": notes, "examples": ex}


def _keywords(spec, where: str) -> dict:
    if not isinstance(spec, dict) or not spec.get("all"):
        raise ValueError(f"{where}: keywords needs {{\"all\": [[a word or its alternatives], ...], \"none\": [forbidden words]}}.")
    groups = spec["all"]
    if not isinstance(groups, list) or len(groups) > 8:
        raise ValueError(f"{where}: keywords 'all' is a list of at most 8 groups.")
    clean = []
    for g in groups:
        g = [g] if isinstance(g, str) else g
        if not isinstance(g, list) or not g:
            raise ValueError(f"{where}: each keyword group is a word or a list of alternatives.")
        clean.append([_t(a, f"{where}: a keyword", 60) for a in g])
    none = spec.get("none") or []
    if not isinstance(none, list):
        raise ValueError(f"{where}: keywords 'none' must be a list.")
    return {"all": clean, "none": [_t(a, f"{where}: a forbidden word", 60) for a in none]}


def validate_set(raw) -> list[dict]:
    """A whole assignment typed by an admin: a list of questions, each with its concept."""
    if not isinstance(raw, list) or not raw:
        raise ValueError("The assignment must be a list with at least one question.")
    if len(raw) > SET_MAX:
        raise ValueError(f"The assignment has {len(raw)} questions; the limit is {SET_MAX}.")
    return [validate_question(q, f"Question {n}", need_concept=True) for n, q in enumerate(raw, 1)]


def validate_practice(raw, taught: dict[str, str]) -> list[dict]:
    """A lesson's practice bank. Each question names a concept the lesson teaches (`taught`: normalised -> label)."""
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        raise ValueError("The practice questions must be a list.")
    if len(raw) > PRACTICE_MAX:
        raise ValueError(f"There are {len(raw)} practice questions; the limit is {PRACTICE_MAX}.")
    out = []
    for n, q in enumerate(raw, 1):
        where = f"Practice question {n}"
        clean = validate_question(q, where, need_concept=True)
        if R.norm_concept(clean["concept"]) not in taught:
            raise ValueError(f"{where}: the concept '{clean['concept']}' is not taught in this lesson. Use one of: {', '.join(taught.values())}.")
        clean["concept"] = taught[R.norm_concept(clean["concept"])]
        out.append(clean)
    return out


# ------------------------------------------------------------------ size and targets
def size_for(table: list[dict], accuracy: float | None, fallback_pct: float) -> tuple[int, int, bool]:
    """(question count, the band's lowest per cent, whether the fallback was used). The class's per cent correct picks the band; with no
    answers at all the class cannot be measured, so the mastery threshold stands in (a typical band, not the lightest)."""
    used_fallback = accuracy is None
    pct = fallback_pct if accuracy is None else accuracy
    for band in sorted(table, key=lambda b: -int(b["min_pct"])):
        if pct >= int(band["min_pct"]):
            return int(band["questions"]), int(band["min_pct"]), used_fallback
    return int(sorted(table, key=lambda b: int(b["min_pct"]))[0]["questions"]), 0, used_fallback


def class_accuracy(questions: list[dict]) -> tuple[int, int, float | None]:
    """(answers, correct, per cent) over the class's closed questions, every attempt counted."""
    counted = [q for q in questions if q["responders"] > 0]
    answers, right = sum(q["responders"] for q in counted), sum(q["correct"] for q in counted)
    return answers, right, (right * 100 / answers if answers else None)


@dataclass(frozen=True)
class ConceptWeight:
    key: str
    label: str
    weight: float
    rate: float | None            # first-attempt per cent correct in class, None = not measured
    answers: int
    reasons: tuple[str, ...]


def concept_weights(questions: list[dict], flagged: set[str], dropped: list[str], order: list[str]) -> list[ConceptWeight]:
    """How much each taught concept needs practice. `questions` are the class's closed questions as {concept, attempt, responders, correct}.

    weight = 100 - first-attempt per cent correct (50 when it was not measured), +25 if it needed re-teaching, +25 if it is flagged for
    revision; a section that was unfinished twice and dropped from the carry-over weighs 100 (its concepts were never really taught).
    Only concepts the class reached (or dropped) are eligible: one that carries over to tomorrow is taught tomorrow."""
    first: dict[str, list[int]] = {}
    reteach: set[str] = set()
    seen: dict[str, str] = {}
    for q in questions:
        k = R.norm_concept(q["concept"])
        seen.setdefault(k, q["concept"])
        if q["attempt"] > 1:
            reteach.add(k)
        if q["attempt"] == 1 and q["responders"] > 0:
            acc = first.setdefault(k, [0, 0])
            acc[0] += q["responders"]
            acc[1] += q["correct"]
    drop = {R.norm_concept(d): d for d in dropped}
    out: list[ConceptWeight] = []
    for k in dict.fromkeys([R.norm_concept(c) for c in order]):
        if k not in seen and k not in drop:
            continue
        label = seen.get(k) or drop[k]
        n, ok = first.get(k, [0, 0])
        rate = ok * 100 / n if n else None
        w, why = (100 - rate) if rate is not None else 50.0, []
        if rate is None:
            why.append("not measured in class")
        if k in reteach:
            w, _ = w + 25, why.append("needed re-teaching")
        if k in flagged:
            w, _ = w + 25, why.append("flagged for revision")
        if k in drop:
            w, _ = 100.0, why.append("not reached; summarised here")
        out.append(ConceptWeight(k, label, w + WEIGHT_FLOOR, rate, n, tuple(why)))
    return out


def allocate(n: int, weights: list[ConceptWeight], capacity: dict[str, int]) -> dict[str, int]:
    """How many questions each concept gets: proportional to its weight (largest remainder), never more than the pool holds for it, and the
    leftover goes to the concepts with room, heaviest first. Deterministic."""
    live = [w for w in weights if capacity.get(w.key, 0) > 0]
    got = {w.key: 0 for w in live}
    if not live or n <= 0:
        return got
    total = sum(w.weight for w in live)
    exact = {w.key: n * w.weight / total for w in live}
    for w in live:
        got[w.key] = min(int(exact[w.key]), capacity[w.key])
    order = sorted(live, key=lambda w: (-(exact[w.key] - int(exact[w.key])), -w.weight))
    while sum(got.values()) < n:
        moved = False
        for w in order + sorted(live, key=lambda w: -w.weight):
            if sum(got.values()) >= n:
                break
            if got[w.key] < capacity[w.key]:
                got[w.key] += 1
                moved = True
        if not moved:
            break
    return got


def _pool_item(src: str, concept: str, q: dict, ex: list[str], conf: list[str]) -> dict:
    wrong = dict(q.get("wrong_notes") or {})
    return {**q, "concept": concept, "source": src, "examples": list(q.get("examples") or ex)[:MAX_EXAMPLES], "_conf": conf, "wrong_notes": wrong}


def build_pool(plan: dict, asked: set[str], practice: list[dict]) -> dict[str, list[dict]]:
    """Candidates per concept, best first: the lesson's own practice questions, then class questions that were never asked (a concept the
    class understood never needed its spare questions), then class questions that were asked (a repeat is better than nothing for a concept
    learners struggled with). The final assessment section is skipped: every question in it was asked."""
    pool: dict[str, list[dict]] = {}
    seen: set[str] = set()

    def add(k: str, item: dict) -> None:
        sig = R.norm_concept(item["text"])
        if sig in seen:
            return
        seen.add(sig)
        pool.setdefault(k, []).append(item)

    for p in practice:
        add(R.norm_concept(p["concept"]), _pool_item("practice", p["concept"], validate_question(p, "A practice question", need_concept=True), [], []))
    tiers: dict[str, list[dict]] = {}
    for sec in plan.get("sections", []):
        if sec.get("title") == "Final assessment":
            continue
        for c in sec["concepts"]:
            k = R.norm_concept(c["name"])
            for q in c.get("questions", []):
                # a class question may have no explanation of its own (the poll's is optional): the concept's explanation then stands in, so the review still explains
                clean = validate_question({**q, "concept": c["name"], "explanation": q.get("explanation") or c.get("explanation", "")[:EXPLAIN_MAX] or "See the lesson."},
                                          "A class question", need_concept=True)
                tier = "class" if R.norm_concept(q["text"]) in asked else "lesson"
                tiers.setdefault(tier, []).append((k, _pool_item(tier, c["name"], clean, list(c.get("examples", [])), list(c.get("confusions", [])))))
    for tier in ("lesson", "class"):
        for k, item in tiers.get(tier, []):
            add(k, item)
    return pool


def select_set(n: int, weights: list[ConceptWeight], pool: dict[str, list[dict]], seed: str) -> tuple[list[dict], dict]:
    """The assignment's questions and a record of how they were chosen. Choice questions get a reproducible option order (so the right
    answer is not always first); what is stored is what learners see and what is marked."""
    capacity = {w.key: len(pool.get(w.key, [])) for w in weights}
    quota = allocate(n, weights, capacity)
    chosen: list[dict] = []
    for w in weights:
        items, used_types = list(pool.get(w.key, [])), set()
        for _ in range(quota.get(w.key, 0)):
            pick = next((i for i in items if i["type"] not in used_types), items[0])         # a different kind of question each time, if there is one
            items.remove(pick)
            used_types.add(pick["type"])
            chosen.append(pick)
    out = []
    for pos, item in enumerate(chosen):
        opts = R.shuffle_options(item["options"], item["correct"], item["type"], f"{seed}:{pos}") if item["options"] else []
        out.append({**{k: v for k, v in item.items() if not k.startswith("_")}, "options": opts, "position": pos})
    info = {"requested": n, "chosen": len(out), "shortfall": max(0, n - len(out)),
            "concepts": [{"concept": w.label, "weight": round(w.weight, 1), "rate": None if w.rate is None else round(w.rate), "answers": w.answers,
                          "why": list(w.reasons), "questions": quota.get(w.key, 0), "available": capacity.get(w.key, 0)} for w in weights]}
    return out, info


def summary_of_dropped(dropped: list[dict], plan: dict) -> list[dict]:
    """The take-away's short summary of sections the class never finished: for each, its concepts with a brief explanation and examples."""
    by_name = {R.norm_concept(c["name"]): c for s in plan.get("sections", []) for c in s["concepts"]}
    out = []
    for d in dropped:
        cs = []
        for name in d.get("concepts", []):
            c = by_name.get(R.norm_concept(name))
            cs.append({"name": name, "explanation": (c.get("explanation", "") if c else "")[:R.EXPLANATION_MAX], "examples": list(c.get("examples", []))[:2] if c else []})
        out.append({"title": d.get("title", ""), "concepts": cs})
    return out


def minutes_for(count: int) -> int:
    return max(1, int(round(count * MINUTES_PER_QUESTION / 5.0) * 5)) if count >= 5 else max(1, count)


# ------------------------------------------------------------------ links and buttons
def start_payload(assignment_id: int) -> str:
    return f"{START_PREFIX}{int(assignment_id)}"


def start_link(bot_username: str, assignment_id: int) -> str:
    return f"https://t.me/{bot_username}?start={start_payload(assignment_id)}"


def parse_start(payload: str | None) -> int | None:
    m = re.fullmatch(START_PREFIX + r"(\d{1,9})", (payload or "").strip())
    return int(m.group(1)) if m else None


def cb_answer(question_id: int, option_index: int) -> str:
    return f"{CB}:a:{question_id}:{option_index}"


def cb_skip(question_id: int) -> str:
    return f"{CB}:s:{question_id}"


def parse_cb(data: str | None) -> tuple[str, int, int | None] | None:
    """('a'|'s', question id, option index or None), or None for anything that is not ours or is malformed."""
    parts = (data or "").split(":")
    if len(parts) < 3 or parts[0] != CB or not parts[2].isdigit():
        return None
    if parts[1] == "a" and len(parts) == 4 and parts[3].isdigit():
        return "a", int(parts[2]), int(parts[3])
    if parts[1] == "s" and len(parts) == 3:
        return "s", int(parts[2]), None
    return None


# ------------------------------------------------------------------ the review
@dataclass
class QStat:
    id: int
    concept: str
    text: str
    answers: int = 0
    correct: int = 0
    wrong_counts: dict = field(default_factory=dict)         # wrong answer -> how many chose it


@dataclass
class Review:
    questions: dict[int, QStat]
    concepts: dict[str, dict]                                  # label -> {answers, correct}
    learners: dict[int, dict]                                  # learner -> {answered, correct, wrong: [qid], by_concept: {label: [n, ok]}, unanswered: n}
    weak: list[tuple[str, int, int]]                           # (concept, answers, correct), weakest first; only where enough LEARNERS answered
    small_sample: bool
    submitters: int
    answers_total: int
    correct_total: int


def analyse(questions: list[AQuestion], answers: list[tuple[int, int, str | None, bool]], *, threshold: int, min_responders: int) -> Review:
    """answers: (learner, question id, answer, skipped). Every answer is marked again here, against the marking rule, so a stored mark can
    never disagree with the rule. A concept is weak when at least `min_responders` different learners answered on it and fewer than `threshold`
    per cent of the answers were right: the same small-sample rule as Phase 3, so a group of three never gets a conclusion about "the group"."""
    qs = {q.id: q for q in questions}
    qstats = {q.id: QStat(q.id, q.concept, q.text) for q in questions}
    concepts: dict[str, dict] = {}
    learners: dict[int, dict] = {}
    submitters: set[int] = set()
    for learner, qid, ans, skipped in answers:
        q = qs.get(qid)
        if q is None:
            continue
        submitters.add(learner)
        me = learners.setdefault(learner, {"answered": 0, "correct": 0, "wrong": [], "by_concept": {}, "unanswered": 0, "mark": {}})
        if skipped or ans is None:
            me["unanswered"] += 1
            continue
        ok = mark(q, ans)
        me["answered"] += 1
        me["correct"] += 1 if ok else 0
        me["mark"][qid] = ok
        if not ok:
            me["wrong"].append(qid)
        bc = me["by_concept"].setdefault(q.concept, [0, 0])
        bc[0] += 1
        bc[1] += 1 if ok else 0
        st = qstats[qid]
        st.answers += 1
        st.correct += 1 if ok else 0
        if not ok:
            st.wrong_counts[ans] = st.wrong_counts.get(ans, 0) + 1
        cs = concepts.setdefault(q.concept, {"answers": 0, "correct": 0, "who": set()})
        cs["answers"] += 1
        cs["correct"] += 1 if ok else 0
        cs["who"].add(learner)
    weak = sorted(((c, v["answers"], v["correct"]) for c, v in concepts.items() if len(v["who"]) >= min_responders and v["correct"] * 100 < threshold * v["answers"]),
                  key=lambda t: (t[2] / t[1], -t[1]))
    return Review(qstats, concepts, learners, weak, len(submitters) < min_responders, len(submitters),
                  sum(v["answers"] for v in concepts.values()), sum(v["correct"] for v in concepts.values()))


def review_record(rv: Review, tapped: int, started: int, finished: int, partial: int) -> dict:
    """The aggregate stored on the assignment and shown on the dashboard. No learner appears."""
    return {"tapped": tapped, "started": started, "finished": finished, "partial": partial, "submitters": rv.submitters, "answers": rv.answers_total,
            "correct": rv.correct_total, "small_sample": rv.small_sample,
            "concepts": [{"concept": c, "answers": v["answers"], "correct": v["correct"], "learners": len(v["who"])} for c, v in sorted(rv.concepts.items())],
            "weak": [{"concept": c, "answers": n, "correct": ok} for c, n, ok in rv.weak],
            "questions": [{"id": s.id, "concept": s.concept, "answers": s.answers, "correct": s.correct} for s in rv.questions.values()]}


def most_missed(rv: Review, k: int) -> list[QStat]:
    bad = [s for s in rv.questions.values() if s.answers > 0 and s.correct < s.answers]
    return sorted(bad, key=lambda s: (s.correct / s.answers, -s.answers, s.id))[:max(0, k)]


def why_wrong(q: AQuestion, wrong_answer: str | None) -> str:
    """Why a common wrong answer is wrong: the author's note for that answer, else the question's explanation, else nothing."""
    if wrong_answer is not None:
        for k, note in (q.wrong_notes or {}).items():
            if R.norm_concept(k) == R.norm_concept(wrong_answer):
                return note
    return q.explanation


# ------------------------------------------------------------------ what people read
def _bul(items: list[str]) -> str:
    return "\n".join(f"\u2022 {esc(i)}" for i in items)


def button_text(*, topic: str, count: int, concepts: list[str], summarised: list[str], review_clock: str | None) -> str:
    out = [f"<b>Take-away assignment: {esc(topic)}</b>",
           f"Practice for today\u2019s class: {count} question{'s' if count != 1 else ''}, about {minutes_for(count)} minutes."]
    if concepts:
        out.append("<b>It covers</b>\n" + _bul(concepts[:5]))
    if summarised:
        out.append("It also includes a short summary of what we did not reach: " + esc(", ".join(summarised[:4])) + ".")
    out.append("Tap the button below to receive it from me in a private chat. If you have not used the bot before, Telegram shows a <b>Start</b> button there: press it once and the assignment comes straight to you. "
               "If you do not tap, you will not receive it.")
    out.append(f"Your marked result and the explanations arrive after the morning review{f' at {esc(review_clock)}' if review_clock else ''}.")
    return "\n\n".join(out)


BUTTON_LABEL = "Get take-away assignment"


def intro_text(*, topic: str, count: int, concepts: list[str], summary: list[dict], returning: bool, done: int) -> str:
    head = (f"<b>Welcome back.</b> You have answered {done} of {count} questions of the take-away for {esc(topic)}. Carry on from here."
            if returning else f"<b>Take-away assignment: {esc(topic)}</b>\n{count} question{'s' if count != 1 else ''}, about {minutes_for(count)} minutes.")
    out = [head]
    if not returning:
        if concepts:
            out.append("<b>It covers</b>\n" + _bul(concepts[:6]))
        for s in summary[:3]:
            lines = [f"<b>Not reached in class: {esc(s['title'])}</b>"]
            for c in s["concepts"][:3]:
                lines.append(f"\u2022 <b>{esc(c['name'])}</b>" + (f": {esc(c['explanation'][:350])}" if c.get("explanation") else ""))
                if c.get("examples"):
                    lines.append("  e.g. " + esc("; ".join(c["examples"])))
            out.append("\n".join(lines))
        out.append("Tap an option, or type your answer when the question asks you to. You can answer once, so take a moment. "
                   "You can stop at any time and open the same link again to carry on. Your marked result arrives after the morning review.")
    return "\n\n".join(out)


def question_text(pos: int, total: int, q: AQuestion) -> str:
    how = "Tap your answer." if q.options else "Type your answer and send it."
    return f"<b>Question {pos + 1} of {total}</b> \u00b7 {esc(TYPE_LABELS.get(q.type, q.type))}\n\n{esc(q.text)}\n\n<i>{how}</i>"


def answered_text(pos: int, total: int, q: AQuestion, answer: str | None) -> str:
    mine = "<i>skipped</i>" if answer is None else esc(answer)
    return f"<b>Question {pos + 1} of {total}</b>\n\n{esc(q.text)}\n\nYour answer: {mine} \u2713"


def finished_text(answered: int, total: int, review_clock: str | None) -> str:
    skipped = total - answered
    return (f"<b>That is the whole assignment.</b> You answered {answered} of {total} questions" + (f" and skipped {skipped}" if skipped else "")
            + f". Your marked result, with an explanation of every answer, arrives after the morning review{f' at {esc(review_clock)}' if review_clock else ''}. Well done for finishing.")


CLOSED_TEXT = "This take-away assignment has closed: its review has already been done. A new one is posted after every class."
UNKNOWN_TEXT = "I could not find that assignment. Please use the button in the group."
NOT_MEMBER_TEXT = "This assignment belongs to the MAY LEARNOL group, and I could not see you as a member of it."
NOT_OPEN_TEXT = "This assignment is not open yet. Please try again in a few minutes."
ALREADY_TEXT = "You have already finished this assignment. Your marked result arrives after the morning review."
USE_BUTTONS_TEXT = "For this question please tap one of the options under it."
TOO_LONG_TEXT = f"That answer is too long. Please keep it under {ANSWER_MAX} characters and send it again."
STALE_TEXT = "That question has already been answered."


def _pc(ok: int, n: int) -> str:
    return f"{int(round(ok * 100 / n))}%" if n else "no answers"


def private_result_text(*, topic: str, total: int, me: dict, questions: dict[int, AQuestion], answers: dict[int, str | None], threshold: int) -> str:
    """One learner's own result. Their name is not in it and nobody else sees it."""
    n, ok = me["answered"], me["correct"]
    out = [f"<b>Your result: {ok} of {n} correct ({_pc(ok, n)})</b>\nTake-away assignment: {esc(topic)}"
           + (f"\nYou did not answer {me['unanswered']} question{'s' if me['unanswered'] != 1 else ''}." if me["unanswered"] else "")]
    if me["by_concept"]:
        lines = [f"\u2022 {esc(c)}: {ok_}/{n_} ({_pc(ok_, n_)})" + (" \u2013 revise this" if ok_ * 100 < threshold * n_ else "") for c, (n_, ok_) in sorted(me["by_concept"].items())]
        out.append("<b>By idea</b>\n" + "\n".join(lines))
    wrong = [questions[q] for q in me["wrong"] if q in questions]
    if wrong:
        parts = ["<b>Look again at these</b>"]
        for q in wrong:
            given = answers.get(q.id)
            lines = [f"<b>{esc(q.text)}</b>", f"You wrote: {esc(given)}", f"Correct answer: <b>{esc(q.correct)}</b>"]
            if q.marking_rule in ("accepted", "exact") and q.accepted:
                lines.append("Also accepted: " + esc("; ".join(q.accepted[:3])))
            why = why_wrong(q, given)
            if why:
                lines.append(esc(why))
            if q.examples:
                lines.append("More examples: " + esc("; ".join(q.examples[:2])))
            parts.append("\n".join(lines))
        out.append("\n\n".join(parts))
    elif n:
        out.append("Every answer you gave was right. Excellent work.")
    return "\n\n".join(out)


def group_review_text(*, topic: str, rv: Review, tapped: int, finished: int, partial: int, missed: list[AQuestion], threshold: int, min_responders: int,
                      summarised: list[str]) -> str:
    """The group's review of yesterday's assignment: aggregates only, every percentage with its count, no name beside any mistake."""
    out = [f"<b>Review of the take-away assignment: {esc(topic)}</b>",
           f"{tapped} learner{'s' if tapped != 1 else ''} opened it; {finished} finished it" + (f" and {partial} did part of it" if partial else "") + "."]
    if rv.submitters == 0:
        return "\n\n".join(out + ["No answers were handed in, so there is nothing to review. The assignment from today\u2019s class is still available, and I will mark the next one in the morning."])
    if rv.small_sample:
        out.append(f"Only {rv.submitters} learner{'s' if rv.submitters != 1 else ''} handed in answers (fewer than {min_responders}), so treat these figures as a rough guide.")
    out.append(f"Overall: {R.fmt_rate(rv.correct_total, rv.answers_total)}.")
    if rv.weak:
        out.append("<b>Ideas to revise</b>\n" + "\n".join(f"\u2022 {esc(c)}: {R.fmt_rate(ok, n)}" for c, n, ok in rv.weak) + "\nWe will come back to these in the next class.")
    elif rv.small_sample:
        out.append("With so few learners I cannot say which ideas the group should revise. Each learner has their own corrections in their private result.")
    else:
        out.append(f"No idea fell below {threshold}%. Well done.")
    if missed:
        parts = ["<b>The questions most people missed</b>"]
        for q in missed:
            st = rv.questions[q.id]
            lines = [f"<b>{esc(q.text)}</b>", f"Correct answer: <b>{esc(q.correct)}</b>. {R.fmt_rate(st.correct, st.answers)}."]
            if st.wrong_counts:
                top, n = max(st.wrong_counts.items(), key=lambda kv: (kv[1], kv[0]))
                lines.append(f"The most common wrong answer: {esc(top)} ({n} learner{'s' if n != 1 else ''}).")
                why = why_wrong(q, top)
            else:
                why = q.explanation
            if why:
                lines.append(esc(why))
            if q.examples:
                lines.append("More examples: " + esc("; ".join(q.examples[:2])))
            parts.append("\n".join(lines))
        out.append("\n\n".join(parts))
    if summarised:
        out.append("The assignment also summarised what we did not reach in class: " + esc(", ".join(summarised[:4])) + ".")
    out.append("Everyone who handed in answers has received a private result with their own corrections.")
    return "\n\n".join(out)
