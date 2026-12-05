"""Phase 4 rules: the daily class. Pure: standard library only.

The order of steps is in class_flow.py and the SQL is in class_store.py. Everything that can be decided without Telegram or a database is
decided here, so the document's Phase 4 rules can be tested one by one:

  - what a lesson plan must contain (topic, introduction, objectives, estimated time, sections, final assessment)      validate_lesson
  - how today's class is put together: carried-over sections first, today's lesson, then the final assessment           assemble
  - which lesson is used today: an admin's replacement, one scheduled for the day, or the queue (weak concepts first)    choose_lesson
  - what happens to an unfinished class: what carries over once, what is summarised in the take-away and dropped        split_unfinished
  - what the group is told: the topic announcement and the reminder, in British English                                  topic_text, reminder_text
  - which permissions the classroom lock removes                                                                        locked_permissions
  - the preflight list for the class                                                                                    evaluate_class
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from datetime import date, datetime

from app.cm import assign_rules as AR
from app.cm import session_rules as R
from app.cm.channel_rules import Check, post_instant
from app.cm.session_rules import esc

LESSON_STATUSES = ("draft", "flagged", "approved", "scheduled", "used", "skipped")
CLASS_OUTCOMES = ("", "done", "unfinished", "cancelled", "missed", "skipped")
MISSED_MARK = "Missed: "                                   # a session cancelled by the system for not starting in time carries this at the front of its reason

INTRO_MAX, OBJECTIVES_MAX, OBJECTIVE_ITEM_MAX, UNDERSTAND_MAX, ASSESSMENT_MAX = 700, 6, 160, 6, 20
ASSESSMENT_TITLE = "Final assessment"


# ------------------------------------------------------------------ the lesson plan
def validate_lesson(raw) -> dict:
    """The cleaned lesson, or ValueError with a message an admin can act on. Shape:

      {topic, intro, objectives[], understand[], estimated_minutes?, sections: [...as in session_rules.validate_plan...],
       assessment: [{concept, type, text, options[], correct, explanation}],
       practice: [{concept, type, text, options[] or typed, correct, accepted[]/keywords, marking_rule, explanation, wrong_notes{}, examples[]}]}

    `practice` (Phase 5) is the bank the take-away assignment draws from; it is optional. `assessment` is the final assessment. Each question names a concept taught in the lesson, so a weak result reaches that concept's record."""
    if not isinstance(raw, dict):
        raise ValueError("The lesson must be an object with a topic, an introduction, objectives and sections.")
    topic = R._text(raw.get("topic") if raw.get("topic") else raw.get("title"), "The topic", maximum=R.TITLE_MAX)
    intro = R._text(raw.get("intro"), "The introduction", maximum=INTRO_MAX)
    objectives = R._list(raw.get("objectives"), "The objectives", maximum=OBJECTIVES_MAX, item_max=OBJECTIVE_ITEM_MAX)
    if not objectives:
        raise ValueError("The lesson needs at least one objective: the topic announcement tells learners what they are.")
    understand = R._list(raw.get("understand"), "What learners should understand", maximum=UNDERSTAND_MAX, item_max=OBJECTIVE_ITEM_MAX)
    est = raw.get("estimated_minutes")
    if est in (None, ""):
        est = None
    else:
        if isinstance(est, bool) or not str(est).strip().isdigit() or not 5 <= int(est) <= 240:
            raise ValueError("The estimated study time is a whole number of minutes from 5 to 240, or leave it out and it is worked out.")
        est = int(est)
    plan = R.validate_plan({"title": topic, "sections": raw.get("sections")})
    taught = {R.norm_concept(c["name"]): c["name"] for s in plan["sections"] for c in s["concepts"]}
    aq_raw = raw.get("assessment") or []
    if not isinstance(aq_raw, list):
        raise ValueError("The assessment must be a list of questions.")
    if len(aq_raw) > ASSESSMENT_MAX:
        raise ValueError(f"The assessment has {len(aq_raw)} questions; the limit is {ASSESSMENT_MAX}.")
    assessment = []
    for n, q in enumerate(aq_raw, 1):
        where = f"Assessment question {n}"
        clean_q = R.validate_question(q, where)
        concept = R._text(q.get("concept"), f"{where}: the concept it tests", maximum=R.CONCEPT_MAX)
        if R.norm_concept(concept) not in taught:
            raise ValueError(f"{where}: the concept '{concept}' is not taught in this lesson. Use one of: {', '.join(taught.values())}.")
        assessment.append({"concept": taught[R.norm_concept(concept)], **clean_q})
    practice = AR.validate_practice(raw.get("practice"), taught)
    return {"topic": topic, "intro": intro, "objectives": objectives, "understand": understand, "estimated_minutes": est,
            "sections": plan["sections"], "assessment": assessment, "practice": practice}


def lesson_warnings(lesson: dict, cfg: dict) -> list[str]:
    """Not errors: things an admin should know before approving."""
    out = list(R.plan_warnings({"sections": lesson["sections"]}, int(cfg.get("max_reteach_loops", 3))))
    _, source = build_assessment(lesson)
    if source == "derived":
        out.append("No final assessment was written, so one is made from the last question of each idea that has two or more questions.")
    elif source == "none":
        out.append("There is no final assessment and no idea has a spare question to make one from: the class will end after the last section.")
    need = max((int(b["questions"]) for b in cfg.get("assignment_table", AR.DEFAULT_TABLE)), default=0)
    have = len(lesson.get("practice") or [])
    if have < need:
        out.append(f"The lesson holds {have} practice question(s) for the take-away; the largest assignment in the size table is {need}. "
                   "Class questions that were not asked are used to fill the gap, and an assignment is shorter than the table asks if there are still too few.")
    minutes = estimate_minutes(lesson["sections"], int(cfg.get("question_seconds", 60)), lesson.get("estimated_minutes"))
    cap = int(cfg.get("class_cap_minutes", 240))
    if minutes > cap:
        out.append(f"About {minutes} minutes of work is more than the {cap}-minute class limit. What is not finished carries over to the next class once.")
    return out


def estimate_minutes(sections: list[dict], question_seconds: int, explicit: int | None = None) -> int:
    """The admin's number if there is one, otherwise: two minutes to teach each idea plus the time its first question stays open, with a
    quarter more for re-teaching. Rounded up to five minutes."""
    if explicit:
        return int(explicit)
    seconds = 0.0
    for s in sections:
        for c in s["concepts"]:
            seconds += (0 if c.get("quiz_only") else 120) + question_seconds + 80
    return max(5, int(math.ceil(seconds * 1.25 / 60 / 5) * 5))


def fmt_minutes(n: int) -> str:
    h, m = divmod(int(n), 60)
    if h and m:
        return f"{h} hour{'s' if h != 1 else ''} {m} minutes"
    if h:
        return f"{h} hour{'s' if h != 1 else ''}"
    return f"{m} minutes"


# ------------------------------------------------------------------ the final assessment
def build_assessment(lesson: dict) -> tuple[dict | None, str]:
    """(the final section, where it came from). 'given' = the lesson's own questions; 'derived' = the last question of every idea that
    has at least two; 'none' = no section. Every concept in it is quiz_only (no teaching message) and has exactly one question, so the
    result of each is a plain measure and a weak one is flagged for revision, not re-taught in the middle of an assessment."""
    questions, source = [], "given"
    if lesson.get("assessment"):
        questions = [(q["concept"], {k: q[k] for k in ("type", "text", "options", "correct", "explanation")}) for q in lesson["assessment"]]
    else:
        source = "derived"
        for s in lesson["sections"]:
            for c in s["concepts"]:
                if len(c["questions"]) >= 2:
                    questions.append((c["name"], dict(c["questions"][-1])))
    if not questions:
        return None, "none"
    return ({"title": ASSESSMENT_TITLE, "concepts": [{"name": name[:R.CONCEPT_MAX], "explanation": "", "examples": [], "confusions": [], "reteach": [],
                                                      "questions": [q], "quiz_only": True} for name, q in questions]}, source)


def assemble(lesson: dict | None, carry: dict | None) -> dict:
    """The session plan for one class: the carried-over sections FIRST (each marked carried), then today's lesson, then the final assessment.
    `lesson` and `carry` are plan rows as dicts with topic and sections. Carried-over time counts toward the same cap because it is the
    same session."""
    sections: list[dict] = []
    if carry:
        sections += [dict(copy.deepcopy(s), carried=True) for s in carry["sections"]]
    if lesson:
        sections += copy.deepcopy(lesson["sections"])
        final, _ = build_assessment(lesson)
        if final:
            sections.append(final)
    if lesson and carry:
        title = f"{carry['topic']} (carried over) and {lesson['topic']}"
    elif carry:
        title = f"{carry['topic']} (carried over)"
    elif lesson:
        title = lesson["topic"]
    else:
        raise ValueError("There is nothing to teach: no lesson and nothing carried over.")
    return {"title": title[:R.TITLE_MAX], "sections": sections}


# ------------------------------------------------------------------ choosing today's lesson
@dataclass(frozen=True)
class PlanView:
    id: int
    status: str
    day: date | None
    priority: bool
    carryover: bool
    concepts: frozenset[str]            # normalised concept names the lesson teaches
    topic: str = ""


def choose_carry(day: date, plans: list[PlanView]) -> PlanView | None:
    """The unfinished remainder of an earlier class, if any. It is always finished first."""
    c = [p for p in plans if p.carryover and p.status == "approved" and (p.day is None or p.day <= day)]
    return min(c, key=lambda p: (p.day or date.min, p.id)) if c else None


def choose_lesson(day: date, plans: list[PlanView], revision: set[str]) -> tuple[PlanView | None, str]:
    """(the lesson, why). Order:
        1. an admin's replacement (priority) for today
        2. a lesson an admin scheduled for exactly this day
        3. the queue: the approved lesson that covers most of the concepts that need revising (flagged earlier, or weak in the review),
           and otherwise the oldest.
    Only approved lessons are used: a draft or flagged one waits for an admin."""
    ok = [p for p in plans if p.status == "approved" and not p.carryover]
    pri = [p for p in ok if p.priority and (p.day is None or p.day == day)]
    if pri:
        return max(pri, key=lambda p: p.id), "chosen by an admin for today"
    sched = [p for p in ok if p.day == day]
    if sched:
        return min(sched, key=lambda p: p.id), "scheduled for today"
    queue = [p for p in ok if p.day is None or p.day < day]
    if not queue:
        return None, "nothing is approved"
    best = max(queue, key=lambda p: (len(p.concepts & revision), -p.id))
    if revision and best.concepts & revision:
        return best, "it covers concepts that need revising"
    return best, "next in the queue"


def runway(plans: list[PlanView], day: date) -> int:
    """Days of approved lessons ahead: one per approved lesson that is not a carry-over and is not dated in the past."""
    return sum(1 for p in plans if p.status in ("approved", "scheduled") and not p.carryover and (p.day is None or p.day >= day))


# ------------------------------------------------------------------ carry-over
def split_unfinished(plan: dict, cursor: dict) -> tuple[list[dict], list[dict]]:
    """(sections to carry over, sections dropped) when a class stops at its cursor.

    What is finished is never repeated (remaining_plan starts at the concept in progress). What is left is carried over ONCE: a
    section that was already carried and is unfinished again is not carried a second time; it is listed for the take-away
    summary (Phase 5) instead."""
    rem = R.remaining_plan(plan, int(cursor.get("sec", 0)), int(cursor.get("con", 0)))
    if rem is None:
        return [], []
    carry, dropped = [], []
    for s in rem["sections"]:
        if s.get("carried"):
            dropped.append({"title": s["title"], "concepts": [c["name"] for c in s["concepts"] if not c.get("quiz_only")] or [c["name"] for c in s["concepts"]]})
        else:
            carry.append(dict(copy.deepcopy(s), carried=True))
    return carry, dropped


def carry_topic(plan: dict, carry_sections: list[dict], lesson_topic: str) -> str:
    return lesson_topic


# ------------------------------------------------------------------ the day's times
def class_instants(day: date, tz: str, cfg: dict) -> dict[str, datetime | None]:
    """The UTC instants of the day's activities (None = switched off). The topic announcement follows the review; with no review it
    goes out half an hour before the reminder (or the class)."""
    def at(key):
        return post_instant(day, cfg[key], tz) if cfg.get(key) else None

    review, reminder, start = at("schedule.group.review"), at("schedule.group.class_reminder"), at("schedule.group.class_start")
    from datetime import timedelta
    topic = review or ((reminder or start) - timedelta(minutes=30) if (reminder or start) else None)
    return {"review": review, "topic": topic, "reminder": reminder, "start": start}


# ------------------------------------------------------------------ what the group reads
def _bul(items: list[str]) -> str:
    return "\n".join(f"\u2022 {esc(i)}" for i in items)


def topic_text(*, topic: str, intro: str, objectives: list[str], understand: list[str], minutes: int, start_clock: str | None, cap_minutes: int,
               carry_topic: str | None = None, changed: bool = False, mistakes_block: str = "", revision: list[str] | None = None) -> str:
    """The topic announcement: topic, short introduction, what learners should understand, objectives, estimated study time, class start
    time (the document's list). British English. Never a learner's name."""
    head = f"<b>{'Change of plan: today\u2019s class is now ' if changed else 'Today\u2019s class: '}{esc(topic)}</b>"
    out = [head]
    if carry_topic:
        out.append(f"<b>First, we finish {esc(carry_topic)}.</b> We did not reach the end of it last time, so we carry on from where we stopped. "
                   "After that we move on to today\u2019s topic.")
    out.append(esc(intro))
    if understand:
        out.append("<b>By the end you should understand</b>\n" + _bul(understand))
    out.append("<b>Objectives</b>\n" + _bul(objectives))
    when = f"The class begins at <b>{esc(start_clock)}</b> and lasts no more than {fmt_minutes(cap_minutes)}." if start_clock else ""
    out.append(f"<b>Study time:</b> about {fmt_minutes(minutes)}. {when}".strip())
    if revision:
        out.append("<b>We will also revisit</b>\n" + _bul(revision[:4]))
    if mistakes_block:
        out.append(mistakes_block)
    return "\n\n".join(out)


def reminder_text(*, topic: str, start_clock: str | None, minutes: int, locked: bool) -> str:
    out = [f"<b>Class reminder</b>\n{esc(topic)} begins{f' at <b>{esc(start_clock)}</b>' if start_clock else ' shortly'}. It will take about {fmt_minutes(minutes)}."]
    if locked:
        out.append("While the class runs, the group is closed for messages. You will answer my questions with the polls and buttons I send. Please be ready on time.")
    else:
        out.append("Please be ready on time and answer my questions in the polls I send.")
    return "\n\n".join(out)


def unlocked_text() -> str:
    return "<b>The class is over.</b> The group is open again, so you can write here as usual. Thank you for taking part."


# ------------------------------------------------------------------ the classroom lock
SEND_FLAGS = ("can_send_messages", "can_send_audios", "can_send_documents", "can_send_photos", "can_send_videos", "can_send_video_notes",
              "can_send_voice_notes", "can_send_polls", "can_send_other_messages", "can_add_web_page_previews")


def locked_permissions(original: dict) -> dict:
    """The group's own permissions with every way of sending switched off. Everything else (invite, pin, change info) stays as it was,
    so unlocking restores exactly what was there. Members answer through polls and buttons, which need no sending right."""
    out = dict(original or {})
    for k in SEND_FLAGS:
        out[k] = False
    return out


# ------------------------------------------------------------------ the preflight (60 minutes before each activity)
@dataclass(frozen=True)
class ClassFacts:
    timezone_valid: bool
    schedule_problems: tuple[str, ...]
    paused: bool
    bot: str                          # ok | not_admin | missing_permissions | removed | unknown
    bot_detail: str
    lock_enabled: bool
    webhook: str                      # ok | errors | missing_updates | unknown | n/a
    webhook_detail: str
    lesson: str                       # ready | none | flagged
    lesson_label: str
    carry_label: str                  # '' when nothing is carried over
    flagged_waiting: int
    runway: int
    runway_warning_days: int
    stale_lock: bool                  # the group is locked and no class is running
    no_messages: bool                 # the bot does not receive the group's messages
    backup: str = "n/a"               # n/a (no lock) | ok (the group's real permissions can be read, so they can be saved first) | unreadable | unknown
    backup_detail: str = ""


# check id -> (alert type, severity when it fails, severity when it only warns)
ALERTS = {
    "schedule": ("class_schedule_invalid", "critical", "warning"),
    "bot": ("class_bot_cannot_run", "critical", "warning"),
    "webhook": ("class_webhook_errors", "warning", "warning"),
    "content": ("class_content_missing", "critical", "warning"),
    "lock": ("class_lock_stuck", "critical", "warning"),
    "backup": ("class_lock_backup", "critical", "warning"),
    "messages": ("class_no_messages", "warning", "warning"),
    "runway": ("class_runway_low", "warning", "warning"),
}


def evaluate_class(f: ClassFacts) -> list[Check]:
    out: list[Check] = []

    def add(id_: str, status: str, detail: str, name: str) -> None:
        out.append(Check(id_, status, detail, name))

    if not f.timezone_valid:
        add("schedule", "fail", "The group has no valid timezone, so no class can be scheduled.", "Timezone and schedule")
        return out
    if f.schedule_problems:
        add("schedule", "fail", " ".join(f.schedule_problems), "Timezone and schedule")
    else:
        add("schedule", "pass", "Timezone and times are valid and in the right order.", "Timezone and schedule")
    if f.paused:
        add("paused", "fail", "The daily class is paused for this group, so nothing will run until it is resumed.", "Not paused")
    else:
        add("paused", "pass", "The daily class is on.", "Not paused")
    bots = {"ok": ("pass", "The bot is an admin and holds the rights it needs."),
            "unknown": ("warn", f"Telegram could not be reached to check the bot's rights. {f.bot_detail}".strip())}
    st, detail = bots.get(f.bot, ("fail", f"{f.bot_detail or 'The bot cannot run the class here.'}"))
    add("bot", st, detail, "Bot online with the rights it needs" + (" (including restricting members)" if f.lock_enabled else ""))
    if f.webhook in ("errors", "missing_updates"):
        add("webhook", "warn" if f.webhook == "errors" else "fail", f.webhook_detail or "Telegram reports problems delivering updates.", "Bot receiving updates")
    elif f.webhook == "unknown":
        add("webhook", "warn", "The webhook state could not be read.", "Bot receiving updates")
    else:
        add("webhook", "pass", "No webhook problems reported.", "Bot receiving updates")
    if f.no_messages:
        add("messages", "warn", "The bot does not receive the group's messages, so mistakes cannot be analysed. Make it an admin or turn off its privacy mode.", "Message access")
    else:
        add("messages", "pass", "The bot receives the group's messages.", "Message access")
    if f.lesson == "ready" or f.carry_label:
        parts = ([f"Carried over: {f.carry_label}."] if f.carry_label else []) + ([f"Today: {f.lesson_label}."] if f.lesson == "ready" else [])
        add("content", "pass", " ".join(parts), "Lesson ready and approved")
    elif f.lesson == "flagged":
        add("content", "fail", f"{f.flagged_waiting} lesson(s) are flagged and wait for review. Approve one, or no class will run.", "Lesson ready and approved")
    else:
        add("content", "fail", "There is no approved lesson for this day and nothing to carry over. Approve one, or no class will run.", "Lesson ready and approved")
    add("lock", "fail" if f.stale_lock else "pass",
        "The group is locked but no class is running. Unlock it from the Classroom page." if f.stale_lock else "The group is not locked, and its original permissions are not waiting to be restored.",
        "Lock state clean")
    if f.backup == "ok":
        add("backup", "pass", "The group's current permissions can be read, so they are saved before the lock and restored after it.", "Original permissions can be backed up")
    elif f.backup == "unreadable":
        add("backup", "fail", f"The bot cannot read the group's current permissions, so it could not save them before locking the group and the lock would not be safe. {f.backup_detail}".strip(), "Original permissions can be backed up")
    elif f.backup == "unknown":
        add("backup", "warn", f"Telegram could not be asked for the group's permissions, so the backup before the lock is not confirmed. {f.backup_detail}".strip(), "Original permissions can be backed up")
    if f.runway < f.runway_warning_days:
        add("runway", "warn", f"Only {f.runway} day(s) of approved lessons remain (warning below {f.runway_warning_days}).", "Lesson runway")
    else:
        add("runway", "pass", f"{f.runway} days of approved lessons remain.", "Lesson runway")
    return out


def alert_for(check: Check) -> tuple[str, str] | None:
    if check.status in ("pass", "skip") or check.id not in ALERTS:
        return None
    typ, on_fail, on_warn = ALERTS[check.id]
    return typ, (on_fail if check.status == "fail" else on_warn)


def plan_status(checks: list[Check]) -> str:
    if any(c.status == "fail" for c in checks):
        return "blocked"
    return "at_risk" if any(c.status == "warn" for c in checks) else "ready"


ALL_CLASS_ALERTS = tuple(a for a, _, _ in ALERTS.values()) + ("class_missed", "class_no_content", "class_closing_failed", "unlock_failed")


# ------------------------------------------------------------------ a sample lesson for the dashboard form
SAMPLE_LESSON = {
    "topic": "Articles: a, an and the",
    "intro": "Small words cause big mistakes. Today we learn when to use a, an and the, so your sentences sound natural.",
    "objectives": ["Choose between a and an by the sound of the next word", "Use the when the listener knows which one you mean"],
    "understand": ["It is the sound, not the spelling, that decides between a and an"],
    "estimated_minutes": 30,
    "sections": copy.deepcopy(R.SAMPLE_PLAN["sections"]),
    "assessment": [{"concept": "a or an", "type": "multiple_choice", "text": "Which is correct?", "options": ["an university", "a university", "a hour", "an uncle's"],
                    "correct": "a university", "explanation": "University begins with the consonant sound /j/."}],
    "practice": [{"concept": "a or an", "type": "fill_in_the_gap", "text": "She waited for ___ hour.", "correct": "an", "accepted": ["an hour"], "marking_rule": "accepted",
                  "explanation": "The h in hour is silent, so the word begins with a vowel sound.", "wrong_notes": {"a": "Hour begins with a vowel sound, so it takes an."},
                  "examples": ["an honest answer", "an heir"]},
                 {"concept": "a or an", "type": "multiple_choice", "text": "Choose the correct phrase.", "options": ["an unicorn", "a unicorn", "an umbrella", "a umbrella"],
                  "correct": "a unicorn", "explanation": "Unicorn begins with the sound /j/, a consonant sound."}],
}
