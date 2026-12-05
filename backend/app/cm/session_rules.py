"""Phase 3 rules: the teaching and assessment engine's decisions. Pure: standard library only.

The order of steps is in session_flow.py and the SQL is in session_store.py. Everything that can be decided without Telegram or a
database is decided here, so the rules the build document states can be tested one by one:

  - what a lesson plan must contain, and what Telegram will accept for a poll (validate_plan)
  - how one answer is marked (mark_answer) and how an understanding rate is shown, always with its respondent count (fmt_rate)
  - what happens after a question: next concept, small sample, re-teach, or flag after the loops are used (decide)
  - what the group is told, in British English, never naming a learner (the *_text functions)
  - group performance and a learner's strengths and areas to improve (summarise, strengths_weaknesses)
"""
from __future__ import annotations

import html
import random
import re
from dataclasses import dataclass
from datetime import datetime

# ------------------------------------------------------------------ vocabulary
QUESTION_TYPES = ("multiple_choice", "sentence_correction", "fill_in_the_gap", "word_identification", "grammar", "vocabulary",
                  "true_or_false", "sentence_construction")
QUESTION_TYPE_LABELS = {"multiple_choice": "Multiple choice", "sentence_correction": "Sentence correction",
                        "fill_in_the_gap": "Fill in the gap", "word_identification": "Word identification", "grammar": "Grammar",
                        "vocabulary": "Vocabulary", "true_or_false": "True or false", "sentence_construction": "Sentence construction"}
SESSION_KINDS = ("class", "sound", "mock", "exam")
GROUP_RUN_KINDS = ("class", "sound")                       # mock and exam are taken privately (Phase 7); this engine runs the group kinds
SESSION_STATUSES = ("scheduled", "running", "paused", "unfinished", "done", "cancelled")
LIVE_STATUSES = ("scheduled", "running", "paused")          # a group can have only one of these at a time
QUESTION_STATUSES = ("new", "open", "closed", "void")
MESSAGE_STATUSES = ("pending", "sending", "sent", "unconfirmed")
PHASES = ("start", "section", "teach", "reteach", "ask", "wait", "result", "section_end", "end")
MARKING_RULE = "option_text"                                # a poll answer is right when the chosen option is the correct one

# Telegram's own limits for a quiz poll. A plan that breaks one is refused up front, never cut short silently.
POLL_QUESTION_MAX, POLL_OPTION_MAX, POLL_EXPLANATION_MAX = 300, 100, 200
POLL_OPTIONS_MIN, POLL_OPTIONS_MAX = 2, 10
MESSAGE_LIMIT = 3800                                        # Telegram allows 4096; this leaves room for the tags
ANSWER_GRACE_SECONDS = 5                                    # an answer that reaches us this long after the window is still counted
CLOSE_GRACE_SECONDS = 5                                     # the question is evaluated this long after its window ends

# ------------------------------------------------------------------ plan limits (not in the document; keep a session a sane size)
MAX_SECTIONS, MAX_CONCEPTS, MAX_QUESTIONS_PER_CONCEPT, MAX_RETEACH = 20, 60, 8, 5
TITLE_MAX, CONCEPT_MAX, EXPLANATION_MAX, EXAMPLE_MAX, MAX_EXAMPLES, MAX_CONFUSIONS = 120, 80, 1500, 300, 8, 5

EDITABLE_SESSION_SETTINGS = (("mastery_threshold", "Mastery threshold (%)"), ("min_responders", "Fewest answers the rule needs"),
                             ("max_reteach_loops", "Re-teach loops per concept"), ("question_seconds", "Seconds a question stays open"),
                             ("time_limit_minutes", "Time limit (minutes)"))


def norm_concept(name: str) -> str:
    """The key a concept is tracked under across sessions: spacing and case do not matter."""
    return " ".join((name or "").split()).casefold()


def esc(text: object) -> str:
    return html.escape(str(text), quote=False)


# ------------------------------------------------------------------ the plan
def _text(v, what: str, *, maximum: int, required: bool = True) -> str:
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise ValueError(f"{what} is missing.")
        return ""
    if not isinstance(v, str):
        raise ValueError(f"{what} must be text.")
    t = " ".join(v.split()) if maximum <= 300 else v.strip().replace("\r\n", "\n")
    if len(t) > maximum:
        raise ValueError(f"{what} is {len(t)} characters; the limit is {maximum}.")
    return t


def _list(v, what: str, *, maximum: int, item_max: int) -> list[str]:
    if v in (None, ""):
        return []
    if not isinstance(v, list):
        raise ValueError(f"{what} must be a list.")
    if len(v) > maximum:
        raise ValueError(f"{what} has {len(v)} items; the limit is {maximum}.")
    return [_text(x, f"An item in {what}", maximum=item_max) for x in v]


def validate_question(q, where: str) -> dict:
    """One question, as a Telegram quiz poll will show it. Every type is answered by choosing an option, because the group is
    locked during a class (Phase 4) and learners answer by poll and button only."""
    if not isinstance(q, dict):
        raise ValueError(f"{where}: a question must be an object.")
    kind = str(q.get("type", "")).strip().lower()
    if kind not in QUESTION_TYPES:
        raise ValueError(f"{where}: type must be one of {', '.join(QUESTION_TYPES)}.")
    text = _text(q.get("text"), f"{where}: the question", maximum=POLL_QUESTION_MAX)
    if kind == "true_or_false":
        options = ["True", "False"]
        raw = str(q.get("correct", "")).strip().lower()
        if raw not in ("true", "false"):
            raise ValueError(f"{where}: the correct answer of a true or false question is True or False.")
        correct = raw.capitalize()
    else:
        options = [_text(o, f"{where}: an option", maximum=POLL_OPTION_MAX) for o in (q.get("options") or [])]
        if not POLL_OPTIONS_MIN <= len(options) <= POLL_OPTIONS_MAX:
            raise ValueError(f"{where}: give {POLL_OPTIONS_MIN} to {POLL_OPTIONS_MAX} options.")
        if len({o.casefold() for o in options}) != len(options):
            raise ValueError(f"{where}: two options are the same.")
        correct = _text(q.get("correct"), f"{where}: the correct answer", maximum=POLL_OPTION_MAX)
        match = [o for o in options if o.casefold() == correct.casefold()]
        if not match:
            raise ValueError(f"{where}: the correct answer must be one of the options.")
        correct = match[0]
    explanation = _text(q.get("explanation"), f"{where}: the explanation", maximum=POLL_EXPLANATION_MAX, required=False)
    return {"type": kind, "text": text, "options": options, "correct": correct, "explanation": explanation}


def validate_plan(raw) -> dict:
    """The cleaned plan, or ValueError with a message an admin can act on. Shape:

      {title, sections: [{title, concepts: [{name, explanation, examples[], confusions[],
                                              reteach: [{explanation, examples[], confusions[]}],
                                              questions: [{type, text, options[], correct, explanation}]}]}]}

    questions[0] is asked first. questions[1], [2], ... are the DIFFERENT questions asked after each re-teach, and reteach[0],
    [1], ... are the re-explanations given before them."""
    if not isinstance(raw, dict):
        raise ValueError("The plan must be an object with a title and sections.")
    title = _text(raw.get("title"), "The title", maximum=TITLE_MAX)
    sections_raw = raw.get("sections")
    if not isinstance(sections_raw, list) or not sections_raw:
        raise ValueError("The plan needs at least one section.")
    if len(sections_raw) > MAX_SECTIONS:
        raise ValueError(f"The plan has {len(sections_raw)} sections; the limit is {MAX_SECTIONS}.")
    sections, seen, total = [], set(), 0
    for si, s in enumerate(sections_raw, 1):
        if not isinstance(s, dict):
            raise ValueError(f"Section {si} must be an object.")
        stitle = _text(s.get("title"), f"Section {si}: the title", maximum=100)
        concepts_raw = s.get("concepts")
        if not isinstance(concepts_raw, list) or not concepts_raw:
            raise ValueError(f"Section {si} needs at least one concept.")
        concepts = []
        for ci, c in enumerate(concepts_raw, 1):
            where = f"Section {si}, concept {ci}"
            if not isinstance(c, dict):
                raise ValueError(f"{where} must be an object.")
            name = _text(c.get("name"), f"{where}: the name", maximum=CONCEPT_MAX)
            if norm_concept(name) in seen:
                raise ValueError(f"{where}: the concept '{name}' appears twice in this plan.")
            seen.add(norm_concept(name))
            where = f"Concept '{name}'"
            reteach_raw = c.get("reteach") or []
            if not isinstance(reteach_raw, list) or len(reteach_raw) > MAX_RETEACH:
                raise ValueError(f"{where}: reteach must be a list of at most {MAX_RETEACH} entries.")
            reteach = [{"explanation": _text(r.get("explanation"), f"{where}: a re-explanation", maximum=EXPLANATION_MAX),
                        "examples": _list(r.get("examples"), f"{where}: re-teach examples", maximum=MAX_EXAMPLES, item_max=EXAMPLE_MAX),
                        "confusions": _list(r.get("confusions"), f"{where}: re-teach confusions", maximum=MAX_CONFUSIONS, item_max=EXAMPLE_MAX)}
                       for r in reteach_raw if isinstance(r, dict)]
            if len(reteach) != len(reteach_raw):
                raise ValueError(f"{where}: every reteach entry must be an object.")
            qs_raw = c.get("questions")
            if not isinstance(qs_raw, list) or not qs_raw:
                raise ValueError(f"{where} needs at least one question.")
            if len(qs_raw) > MAX_QUESTIONS_PER_CONCEPT:
                raise ValueError(f"{where} has {len(qs_raw)} questions; the limit is {MAX_QUESTIONS_PER_CONCEPT}.")
            questions = [validate_question(q, f"{where}, question {n}") for n, q in enumerate(qs_raw, 1)]
            concepts.append({"name": name, "explanation": _text(c.get("explanation"), f"{where}: the explanation", maximum=EXPLANATION_MAX),
                             "examples": _list(c.get("examples"), f"{where}: examples", maximum=MAX_EXAMPLES, item_max=EXAMPLE_MAX),
                             "confusions": _list(c.get("confusions"), f"{where}: confusions", maximum=MAX_CONFUSIONS, item_max=EXAMPLE_MAX),
                             "reteach": reteach, "questions": questions})
        total += len(concepts)
        sections.append({"title": stitle, "concepts": concepts})
    if total > MAX_CONCEPTS:
        raise ValueError(f"The plan has {total} concepts; the limit is {MAX_CONCEPTS}.")
    return {"title": title, "sections": sections}


def plan_warnings(plan: dict, max_loops: int) -> list[str]:
    """Not errors: a plan may be shorter than the loop limit, but the admin should know re-teaching will end early."""
    out = []
    for s in plan["sections"]:
        for c in s["concepts"]:
            n, r = len(c["questions"]), len(c["reteach"])
            if n < max_loops + 1:
                out.append(f"'{c['name']}' has {n} question(s). If learners do not reach the threshold, re-teaching can run "
                           f"{max(n - 1, 0)} time(s) before the concept is flagged (the limit is {max_loops}).")
            elif r < max_loops:
                out.append(f"'{c['name']}' has only {r} prepared re-explanation(s); after that the original explanation is repeated.")
    return out


def plan_counts(plan: dict) -> dict[str, int]:
    return {"sections": len(plan["sections"]), "concepts": sum(len(s["concepts"]) for s in plan["sections"]),
            "questions": sum(len(c["questions"]) for s in plan["sections"] for c in s["concepts"])}


SAMPLE_PLAN = {
    "title": "Test lesson: articles",
    "sections": [{"title": "Using a, an and the", "concepts": [{
        "name": "a or an",
        "explanation": "We use <b>a</b> before a consonant sound and <b>an</b> before a vowel sound. It is the sound that matters, not the spelling.",
        "examples": ["a university (it begins with the sound /j/)", "an hour (the h is silent)"],
        "confusions": ["Choosing by the first letter instead of the first sound."],
        "reteach": [{"explanation": "Say the word aloud. If the first sound is a vowel sound, use an.",
                     "examples": ["an umbrella", "a unicorn"], "confusions": ["An 'h' is not always silent: a house, an honest man."]}],
        "questions": [
            {"type": "multiple_choice", "text": "Choose the correct phrase.", "options": ["a hour", "an hour", "a honest", "an house"],
             "correct": "an hour", "explanation": "The h in hour is silent, so the word starts with a vowel sound."},
            {"type": "fill_in_the_gap", "text": "She is ___ university student.", "options": ["a", "an"], "correct": "a",
             "explanation": "University starts with the sound /j/."}]}]}]}


# ------------------------------------------------------------------ settings of one session
def session_settings(cfg: dict, kind: str, time_limit_minutes: int | None = None) -> dict:
    """The numbers a session runs on, copied from the chat's effective settings when it is created, so a change to the
    defaults in the middle of a lesson cannot change its rules. An admin can edit them for this session only."""
    cap = cfg["sound_lesson_cap_minutes"] if kind == "sound" else cfg["class_cap_minutes"]
    return {"mastery_threshold": int(cfg["mastery_threshold"]), "min_responders": int(cfg["min_responders"]),
            "max_reteach_loops": int(cfg["max_reteach_loops"]), "question_seconds": int(cfg.get("question_seconds", 60)),
            "time_limit_minutes": int(time_limit_minutes or cap)}


@dataclass(frozen=True)
class AnswerEvent:
    """One `poll_answer` update, reduced to what the engine needs. received_at is when OUR server got it: Telegram puts no
    time on a poll answer, so response seconds are measured to this moment."""
    poll_id: str
    learner_id: int
    option_ids: tuple[int, ...]
    received_at: datetime
    username: str | None = None


# ------------------------------------------------------------------ marking and rates
def mark_answer(options: list[str], correct: str, option_ids: list[int]) -> tuple[str, bool] | None:
    """(the option text chosen, whether it is right). None when the update is not one valid choice (a retracted vote)."""
    if len(option_ids) != 1 or not 0 <= option_ids[0] < len(options):
        return None
    chosen = options[option_ids[0]]
    return chosen, chosen == correct


def shuffle_options(options: list[str], correct: str, qtype: str, seed: str) -> list[str]:
    """A fixed order for true or false, otherwise a reproducible shuffle (so the right answer is not always the first),
    recorded with the question so what Telegram showed is what is marked."""
    if qtype == "true_or_false":
        return list(options)
    out = list(options)
    random.Random(seed).shuffle(out)
    return out


def pct(correct: int, responders: int) -> int | None:
    return None if responders <= 0 else int(round(correct * 100 / responders))


def fmt_rate(correct: int, responders: int) -> str:
    """Every percentage is shown with the number of people behind it."""
    p = pct(correct, responders)
    if p is None:
        return "no answers (0 answered)"
    return f"{p}% ({correct} of {responders} answered correctly)"


@dataclass(frozen=True)
class Decision:
    action: str            # met | small_sample | reteach | flag | unfinished
    responders: int
    correct: int
    reason: str = ""


def decide(*, responders: int, correct: int, threshold: int, min_responders: int, loops_used: int, max_loops: int,
           has_next_question: bool, time_left: bool) -> Decision:
    """After a question closes. The order is the document's:
      fewer than min_responders answers  -> the rule does not apply; carry on with a note that the sample was small
      at or above the threshold          -> next concept
      below the threshold                -> re-teach and ask a different question, until the threshold is met, the loops are
                                            used (then the concept is flagged for revision) or the time limit is reached."""
    if responders < min_responders:
        return Decision("small_sample", responders, correct, f"only {responders} answered; the rule needs {min_responders}")
    if correct * 100 >= threshold * responders:
        return Decision("met", responders, correct)
    if loops_used >= max_loops:
        return Decision("flag", responders, correct, f"still below {threshold}% after {max_loops} re-teach loop(s)")
    if not has_next_question:
        return Decision("flag", responders, correct, f"still below {threshold}% and no further question was prepared")
    if not time_left:
        return Decision("unfinished", responders, correct, "the time limit was reached")
    return Decision("reteach", responders, correct)


def next_concept(plan: dict, sec: int, con: int) -> tuple[int, int] | None:
    """The next concept in the SAME section, or None when the section is finished."""
    return (sec, con + 1) if con + 1 < len(plan["sections"][sec]["concepts"]) else None


def remaining_plan(plan: dict, sec: int, con: int) -> dict | None:
    """What is left when a session stops at (sec, con): the unfinished concept and everything after it. Completed sections
    and concepts are never repeated. Phase 4 starts the carry-over session from this."""
    if sec >= len(plan["sections"]):
        return None
    sections = [{**plan["sections"][sec], "concepts": plan["sections"][sec]["concepts"][con:]}] + plan["sections"][sec + 1:]       # keeps the section's other keys (carried)
    sections = [s for s in sections if s["concepts"]]
    return {"title": plan["title"], "sections": sections} if sections else None


@dataclass(frozen=True)
class ConceptResult:
    concept: str
    rate: int | None            # the understanding rate of its LAST question, None if too few answered
    responders: int
    loops: int
    flagged: bool = False


def section_mastery(results: list[ConceptResult]) -> float | None:
    rates = [r.rate for r in results if r.rate is not None]
    return round(sum(rates) / len(rates), 1) if rates else None


# ------------------------------------------------------------------ strengths and areas to improve (per learner)
STRENGTH_MIN_ATTEMPTS, STRENGTH_PCT = 2, 80


def strengths_weaknesses(per_concept: dict[str, tuple[int, int]], threshold: int) -> tuple[list[str], list[str]]:
    """per_concept: concept -> (answers, correct). A concept counts only after two answers, so one lucky guess or one slip
    does not label a learner."""
    strong, weak = [], []
    for concept, (n, ok) in sorted(per_concept.items()):
        if n < STRENGTH_MIN_ATTEMPTS:
            continue
        if ok * 100 >= STRENGTH_PCT * n:
            strong.append(concept)
        elif ok * 100 < threshold * n:
            weak.append(concept)
    return strong, weak


# ------------------------------------------------------------------ group performance
def summarise(questions: list[dict], participants: int, flagged: list[str], threshold: int, min_responders: int) -> dict:
    """questions: closed questions as {concept, attempt, text, responders, correct}. Aggregates only: no learner appears."""
    counted = [q for q in questions if q["responders"] > 0]
    answers = sum(q["responders"] for q in counted)
    right = sum(q["correct"] for q in counted)
    hardest = sorted((q for q in counted if q["correct"] < q["responders"]), key=lambda q: (q["correct"] / q["responders"], -q["responders"]))[:3]
    last: dict[str, dict] = {}
    for q in sorted(questions, key=lambda q: q["attempt"]):
        last[norm_concept(q["concept"])] = q
    needs = [q["concept"] for q in last.values() if q["responders"] >= min_responders and q["correct"] * 100 < threshold * q["responders"]]
    for name in flagged:
        if name not in needs:
            needs.append(name)
    return {"answers": answers, "correct": right, "incorrect": answers - right, "correct_pct": pct(right, answers),
            "incorrect_pct": pct(answers - right, answers), "participants": participants,
            "hardest": [{"text": q["text"], "concept": q["concept"], "pct": pct(q["correct"], q["responders"]), "responders": q["responders"]} for q in hardest],
            "needs_work": needs}


# ------------------------------------------------------------------ what the group reads (HTML, British English, no names)
def _bullets(items: list[str], italic: bool = False) -> str:
    return "\n".join(f"\u2022 {'<i>' + esc(i) + '</i>' if italic else esc(i)}" for i in items)


def opening_text(plan: dict) -> str:
    n = plan_counts(plan)
    return (f"<b>{esc(plan['title'])}</b>\n\nToday we will work through {n['sections']} section{'s' if n['sections'] != 1 else ''} "
            f"and {n['concepts']} idea{'s' if n['concepts'] != 1 else ''}. After each idea I will ask one short question. "
            "Please answer it in the poll that follows.")


def section_text(plan: dict, sec: int) -> str:
    s = plan["sections"][sec]
    return (f"<b>Section {sec + 1} of {len(plan['sections'])}: {esc(s['title'])}</b>\n\nIn this section:\n"
            + _bullets([c["name"] for c in s["concepts"]]))


def teach_text(concept: dict) -> str:
    out = [f"<b>{esc(concept['name'])}</b>", concept["explanation"]]       # explanations may carry the allowed tags
    if concept["examples"]:
        out.append("<b>Examples</b>\n" + _bullets(concept["examples"], italic=True))
    if concept["confusions"]:
        out.append("<b>Be careful</b>\n" + _bullets(concept["confusions"]))
    return "\n\n".join(out)


def reteach_text(concept: dict, loop_no: int, max_loops: int) -> str:
    r = concept["reteach"][loop_no - 1] if loop_no - 1 < len(concept["reteach"]) else None
    head = f"<b>Let us look at {esc(concept['name'])} once more</b> (go {loop_no} of {max_loops})"
    if r is None:
        return head + "\n\n" + concept["explanation"]
    out = [head, r["explanation"]]
    if r["examples"]:
        out.append("<b>More examples</b>\n" + _bullets(r["examples"], italic=True))
    if r["confusions"]:
        out.append("<b>What people often mix up</b>\n" + _bullets(r["confusions"]))
    return "\n\n".join(out)


def result_text(concept: str, d: Decision, *, threshold: int, min_responders: int, correct_answer: str, loops_left: int = 0) -> str:
    """Aggregates only. Never a name, never who got it wrong."""
    head = f"<b>Check: {esc(concept)}</b>\nThe answer was <b>{esc(correct_answer)}</b>."
    if d.action == "small_sample" and d.responders == 0:
        return head + f"\n\nNobody answered, so there is nothing to judge (I need at least {min_responders} answers). We will move on."
    if d.action == "small_sample":
        return (head + f"\n\nOnly {d.responders} answered, so the sample is too small to judge (I need at least {min_responders}). "
                f"Understanding was {fmt_rate(d.correct, d.responders)}. We will move on.")
    line = f"\n\nUnderstanding: <b>{fmt_rate(d.correct, d.responders)}</b>. The target is {threshold}%."
    if d.action == "met":
        return head + line + " That is enough, so we will move on."
    if d.action == "reteach":
        return head + line + f" That is below the target, so let us go through it again ({loops_left} go{'es' if loops_left != 1 else ''} left)."
    if d.action == "flag":
        return head + line + " We have not got there yet. I have noted this idea for revision and we will come back to it. Let us move on."
    return head + line + " We have reached the time limit for this session."


def void_text(concept: str) -> str:
    return f"<b>Check: {esc(concept)}</b>\nThat question may not have reached everyone, so I have not counted it. We will move on."


def unfinished_text(title: str) -> str:
    return (f"<b>That is all the time we have for {esc(title)}.</b>\nWhat we have finished is saved, and nothing will be repeated. "
            "We will carry on from where we stopped.")


def summary_text(title: str, s: dict, threshold: int) -> str:
    out = [f"<b>Summary: {esc(title)}</b>"]
    if s["answers"] == 0:
        out.append("Nobody answered a question in this session.")
    else:
        out.append(f"Correct: <b>{s['correct_pct']}%</b> ({s['correct']} of {s['answers']} answers). "
                   f"Incorrect: <b>{s['incorrect_pct']}%</b> ({s['incorrect']} of {s['answers']} answers).\n"
                   f"{s['participants']} learner{'s' if s['participants'] != 1 else ''} took part.")
    if s["hardest"]:
        out.append("<b>The questions that were hardest</b>\n" + "\n".join(
            f"\u2022 {esc(h['text'])} \u2014 {h['pct']}% correct ({h['responders']} answered)" for h in s["hardest"]))
    if s["needs_work"]:
        out.append("<b>Ideas that need more work</b>\n" + _bullets(s["needs_work"]))
    return "\n\n".join(out)


def split_message(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Pieces under Telegram's limit, cut at paragraph boundaries (then lines, then words). Each piece is a whole number of
    paragraphs, so no HTML tag is cut in half; the texts built above keep each tag inside one paragraph or line."""
    if len(text) <= limit:
        return [text]
    pieces, cur = [], ""
    for para in text.split("\n\n"):
        for unit in ([para] if len(para) <= limit else _cut(para, limit)):
            if cur and len(cur) + 2 + len(unit) > limit:
                pieces.append(cur)
                cur = unit
            else:
                cur = f"{cur}\n\n{unit}" if cur else unit
    if cur:
        pieces.append(cur)
    return pieces


def _cut(para: str, limit: int) -> list[str]:
    out, cur = [], ""
    for line in re.split(r"(?<=\n)", para):
        while len(line) > limit:                      # a single line longer than the limit: cut at a space
            at = line.rfind(" ", 0, limit) or limit
            out.append(line[:at].rstrip("\n"))
            line = line[at:].lstrip()
        if cur and len(cur) + len(line) > limit:
            out.append(cur.rstrip("\n"))
            cur = line
        else:
            cur += line
    if cur:
        out.append(cur.rstrip("\n"))
    return out


# ------------------------------------------------------------------ idempotency keys
def step_key_name(session_id: int, step: int, resume: int = 0) -> str:
    """The job key's last part. step is bumped every time the session waits; resume is bumped every time an admin resumes it."""
    return f"s{session_id}.a{step}" + (f".r{resume}" if resume else "")


def message_key(session_id: int, name: str, piece: int = 1) -> str:
    return f"{session_id}:{name}:{piece}"
