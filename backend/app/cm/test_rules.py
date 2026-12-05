"""Phase 7 rules: the Saturday mock test and the three-weekly examination. Pure: standard library only.

The order of steps is in test_flow.py and the SQL is in test_store.py. Everything that can be decided without Telegram or a database is decided here,
so the document's Phase 7 rules can be tested one by one:

  - WHEN a test is held (the Saturday, the three-week cycle, the day an exam replaces the mock), and every job's time    planned_days, params, job_times
  - what a test contains: 20 mixed questions weighted toward low mastery; 40 to 60 questions in sections from all three weeks   build_test
  - the timer of one attempt, and when a test can be started                                                            deadline, expired, start_state
  - the score, the section scores and the concept scores (an unanswered question is wrong)                              score_attempt
  - what the group learns: the weak ideas (never from a small sample), the hardest questions, the leaderboard           analyse_test, ranking
  - what people read, in British English, never naming a learner next to a mistake                                      the *_text functions
  - the preflight list                                                                                                  evaluate_test
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.cm import assign_rules as AR
from app.cm import session_rules as R
from app.cm.channel_rules import Check, plan_status, post_instant  # noqa: F401  (plan_status is re-exported for the flow)
from app.cm.session_rules import esc

# ------------------------------------------------------------------ vocabulary
KINDS = ("mock", "exam")
LABELS = {"mock": "Mock test", "exam": "Examination"}
LABELS_LOWER = {"mock": "mock test", "exam": "examination"}
STATUSES = ("planned", "draft", "ready", "open", "closed", "released", "cancelled", "missed")
EDITABLE_STATUSES = ("planned", "draft", "ready")            # not opened yet
LIVE_STATUSES = ("planned", "draft", "ready", "open", "closed")
FINAL_ATTEMPT = ("submitted", "expired", "stopped")
ATTEMPT_STATUSES = ("in_progress",) + FINAL_ATTEMPT
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

MIN_QUESTIONS = {"mock": 10, "exam": 40}                     # a smaller set is blocked (the document: 20 questions; 40 to 60 questions)
MAX_QUESTIONS = 60
SECTION_DEFAULT = {"mock": "Mock test", "exam": "Examination"}
PREPARE_EXTRA_MINUTES = 60                                   # the set is built this long before its preflight, so an admin can still fix it
ANNOUNCE_FAR_HOURS, ANNOUNCE_NEAR_HOURS = 24, 1              # the document: announced 24 hours and 1 hour before
LATE_ANNOUNCE_HOURS = 2                                      # a 24-hour announcement that would go out with under two hours left is not sent
HORIZON_DAYS = 8                                             # the planner creates tests this far ahead (today and the next seven days)
START_PREFIX = "tst_"
CB = "ts"                                                    # callback data: ts:a:<question id>:<option index> | ts:s:<question id>
BUTTON_LABEL = {"mock": "Start the mock test", "exam": "Start the examination"}
LEADERBOARD_MODES = ("names", "ranks", "off")
LEARNER_UNKNOWN = "a learner"


# ------------------------------------------------------------------ a question
@dataclass(frozen=True)
class TQuestion(AR.AQuestion):
    """A test question: an assignment question plus the section it belongs to and the week (of the cycle) its idea was taught."""
    section: str = ""
    week: int | None = None


# ------------------------------------------------------------------ links and buttons
def start_payload(test_id: int) -> str:
    return f"{START_PREFIX}{int(test_id)}"


def start_link(bot_username: str, test_id: int) -> str:
    return f"https://t.me/{bot_username}?start={start_payload(test_id)}"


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


# ------------------------------------------------------------------ when a test is held
def clock_for(kind: str, cfg: dict) -> str | None:
    """The time of day of a kind of test. The examination falls back to the mock test's time. None = not held."""
    mock = cfg.get("schedule.group.mock_test_time") or None
    if kind == "mock":
        return mock
    return cfg.get("schedule.group.exam_time") or mock


def enabled(kind: str, cfg: dict) -> bool:
    if not cfg.get(f"{kind}.enabled", True) or not clock_for(kind, cfg):
        return False
    return kind != "exam" or bool(cfg.get("exam.first_date"))


def exam_dates(cfg: dict, days: list[date]) -> list[date]:
    """Which of `days` are examination days: the first date, then every `schedule.group.exam_every_weeks` weeks."""
    if not cfg.get("exam.first_date"):
        return []
    first = date.fromisoformat(str(cfg["exam.first_date"]))
    every = max(1, int(cfg.get("schedule.group.exam_every_weeks") or 3)) * 7
    return [d for d in days if d >= first and (d - first).days % every == 0]


def planned_days(today: date, cfg: dict, horizon: int = HORIZON_DAYS) -> list[tuple[str, date]]:
    """(kind, local date) of every test the settings call for in the next `horizon` days. An examination replaces that day's mock test."""
    days = [today + timedelta(days=i) for i in range(horizon)]
    exams = set(exam_dates(cfg, days)) if enabled("exam", cfg) else set()
    out: list[tuple[str, date]] = []
    if enabled("mock", cfg):
        wd = WEEKDAYS.index(str(cfg.get("schedule.group.mock_test_weekday") or "saturday").lower())
        out += [("mock", d) for d in days if d.weekday() == wd and not (cfg.get("exam.replaces_mock", True) and d in exams)]
    out += [("exam", d) for d in sorted(exams)]
    return sorted(out, key=lambda x: (x[1], x[0]))


def params(kind: str, day: date, tz: str, cfg: dict) -> dict | None:
    """What the settings say about the test of `day`: its opening instant (UTC), timer, pass mark, window and size. None when no time is set."""
    clock = clock_for(kind, cfg)
    if not clock:
        return None
    start = post_instant(day, clock, tz)
    return {"scheduled_for": start, "duration_minutes": int(cfg[f"{kind}.duration_minutes"]), "pass_mark": int(cfg[f"{kind}.pass_mark"]),
            "window_closes_at": start + timedelta(hours=int(cfg[f"{kind}.window_hours"])), "question_count": int(cfg[f"{kind}.question_count"])}


def job_times(start: datetime, cfg: dict) -> dict[str, datetime]:
    """When each step of one test runs. `pre` is the preflight (24 hours before, the document's lead for tests); the set is built an hour before it."""
    pre = start - timedelta(minutes=int(cfg["preflight_lead_minutes_tests"]))
    return {"prepare": pre - timedelta(minutes=PREPARE_EXTRA_MINUTES), "pre": pre, "ann24": start - timedelta(hours=ANNOUNCE_FAR_HOURS),
            "ann1": start - timedelta(hours=ANNOUNCE_NEAR_HOURS), "open": start}


def follows_settings(origin: str, status: str, start: datetime, now: datetime) -> bool:
    """An automatic test follows an edited setting until its 24-hour announcement is due; after that its time is what learners were told, and only
    Reschedule (which tells them) changes it. A test an admin made by hand never follows the settings."""
    return origin == "auto" and status in EDITABLE_STATUSES and now < start - timedelta(hours=ANNOUNCE_FAR_HOURS)


def window_of(kind: str, cfg: dict, start: datetime) -> datetime:
    return start + timedelta(hours=int(cfg[f"{kind}.window_hours"]))


def cycle_of(kind: str, day: date, cfg: dict) -> tuple[date, date]:
    """The lessons a test covers: the `test.lookback_days` before a mock test, the `schedule.group.exam_every_weeks` weeks before an examination. Inclusive."""
    days = int(cfg.get("test.lookback_days", 7)) if kind == "mock" else max(1, int(cfg.get("schedule.group.exam_every_weeks") or 3)) * 7
    return day - timedelta(days=days), day - timedelta(days=1)


def week_of(day: date, start: date) -> int:
    return max(1, (day - start).days // 7 + 1)


# ------------------------------------------------------------------ the timer
def deadline(started: datetime, duration_minutes: int) -> datetime:
    return started + timedelta(minutes=int(duration_minutes))


def seconds_left(due: datetime, now: datetime) -> int:
    return max(0, int((due - now).total_seconds()))


def expired(due: datetime, now: datetime, grace_seconds: int) -> bool:
    """The timer has run out. An answer that reaches us within the grace is still counted (the mock test gives a little, the examination none)."""
    return now > due + timedelta(seconds=max(0, int(grace_seconds)))


def start_state(status: str, now: datetime, opens: datetime, closes: datetime) -> str:
    """'ok' | 'not_open' | 'closed' | 'unknown' for a learner who taps the button."""
    if status in ("cancelled", "missed"):
        return "unknown"
    if status in ("planned", "draft", "ready"):
        return "ok" if (now >= opens and now < closes and status == "ready") else ("closed" if now >= closes else "not_open")
    if status == "open":
        return "ok" if now < closes else "closed"
    return "closed"


def attempts_allowed(allow_retake: bool, retake_learners: tuple[int, ...], learner_id: int) -> int:
    """One attempt, plus one more when an admin allowed a retake (for everyone, or for this learner)."""
    return 2 if (allow_retake or learner_id in retake_learners) else 1


# ------------------------------------------------------------------ writing a set by hand
def validate_set(raw, kind: str) -> list[dict]:
    """A whole test typed by an admin: a list of questions, each with its concept and (optionally) its section. Every question has an explanation and a marking rule."""
    if not isinstance(raw, list) or not raw:
        raise ValueError("The test must be a list with at least one question.")
    if len(raw) > MAX_QUESTIONS:
        raise ValueError(f"The test has {len(raw)} questions; the limit is {MAX_QUESTIONS}.")
    out = []
    for n, q in enumerate(raw, 1):
        clean = AR.validate_question(q, f"Question {n}", need_concept=True)
        section = R._text(q.get("section") if isinstance(q, dict) else None, f"Question {n}: the section", maximum=80, required=False)
        clean["section"] = section or SECTION_DEFAULT[kind]
        out.append(clean)
    return out


def set_problems(kind: str, questions: list[dict | TQuestion], asked: int) -> tuple[list[str], list[str]]:
    """(blocking, warnings) about a set that is about to be used. A set below the minimum does not open."""
    blocking, warnings = [], []
    n = len(questions)
    low = MIN_QUESTIONS[kind]
    if n == 0:
        blocking.append("The test has no questions.")
    elif n < low:
        blocking.append(f"The test has {n} question(s); a {LABELS_LOWER[kind]} needs at least {low}.")
    elif n < asked:
        warnings.append(f"The test has {n} question(s), not the {asked} the settings ask for.")
    sections = {(q["section"] if isinstance(q, dict) else q.section) for q in questions}
    if kind == "exam" and n and len(sections) < 2:
        warnings.append("The examination has a single section.")
    return blocking, warnings


# ------------------------------------------------------------------ building a set from what was taught
@dataclass(frozen=True)
class Source:
    """One lesson taught in the cycle: its plan and its practice bank, and what the class was already asked."""
    session_id: int
    day: date
    kind: str                                   # class | sound
    title: str
    plan: dict
    practice: tuple
    asked: frozenset


def concept_weights(labels: dict[str, str], stats: dict[str, tuple[int, int]], flagged: set[str], mock: dict[str, tuple[int, int]]) -> list[AR.ConceptWeight]:
    """How much each concept needs testing. `labels`: normalised concept -> label (the concepts the pool holds); `stats`: the class's answers and correct answers
    for each concept; `mock`: the same from the mock tests of the cycle (empty for a mock test itself, so an examination counts the mocks, as the document says).

    weight = 100 - per cent correct (50 when it was never measured) + 25 if it is flagged for revision, plus a small floor so a well-understood idea still appears."""
    out = []
    for k, label in labels.items():
        n, ok = stats.get(k, (0, 0))
        mn, mok = mock.get(k, (0, 0))
        n, ok = n + mn, ok + mok
        rate = ok * 100 / n if n else None
        w, why = (100 - rate) if rate is not None else 50.0, []
        if rate is None:
            why.append("not measured")
        elif rate < 60:
            why.append(f"low mastery ({round(rate)}%)")
        if mn and mok * 100 < 60 * mn:
            why.append(f"weak in the mock tests ({round(mok * 100 / mn)}%)")
        if k in flagged:
            w, _ = w + 25, why.append("flagged for revision")
        out.append(AR.ConceptWeight(k, label, w + AR.WEIGHT_FLOOR, rate, n, tuple(why)))
    return out


def spread_types(items: list[dict]) -> list[dict]:
    """Mixed formats: every kind of question is spread evenly through the set (the k-th of n questions of a kind sits at (k + 0.5) / n of the way through), so a rare
    format is not bunched at the start or the end. Deterministic; the order within a kind is kept."""
    count: dict[str, int] = {}
    for q in items:
        count[q["type"]] = count.get(q["type"], 0) + 1
    seen: dict[str, int] = {}
    keyed = []
    for i, q in enumerate(items):
        k = seen.get(q["type"], 0)
        seen[q["type"]] = k + 1
        keyed.append(((k + 0.5) / count[q["type"]], i, q))
    return [q for _, _, q in sorted(keyed, key=lambda t: (t[0], t[1]))]


def week_quotas(n: int, capacity: dict[int, int]) -> dict[int, int]:
    """How many questions each week of the cycle gets: an equal share, never more than the week's pool holds; what a thin week cannot give goes to the weeks with room."""
    weeks = sorted(w for w, c in capacity.items() if c > 0)
    got = {w: 0 for w in weeks}
    if not weeks or n <= 0:
        return got
    base, extra = divmod(n, len(weeks))
    for i, w in enumerate(weeks):
        got[w] = min(capacity[w], base + (1 if i < extra else 0))
    while sum(got.values()) < n:
        moved = False
        for w in sorted(weeks, key=lambda x: (-(capacity[x] - got[x]), x)):
            if sum(got.values()) >= n:
                break
            if got[w] < capacity[w]:
                got[w] += 1
                moved = True
        if not moved:
            break
    return got


def build_test(kind: str, cfg: dict, day: date, sources: list[Source], stats: dict[str, tuple[int, int]], flagged: set[str],
               mock: dict[str, tuple[int, int]], seed: str) -> tuple[list[dict], dict]:
    """(the questions, the record of how they were chosen). The questions come only from lessons that were taught in the cycle and that an admin approved (their practice
    banks and their class questions), so nothing here was written by a model on the day.

    A mock test: `mock.question_count` questions from the lessons of the last week, weighted toward the concepts the class has not mastered, in mixed formats.
    An examination: `exam.question_count` questions in sections, one section for each week of the cycle, weighted the same way and counting the mock tests too."""
    start, end = cycle_of(kind, day, cfg)
    asked_n = int(cfg[f"{kind}.question_count"])
    pools: dict[int, dict[str, list[dict]]] = {}          # week -> concept -> questions
    labels: dict[str, str] = {}
    seen: set[str] = set()
    skipped: list[str] = []
    used: list[dict] = []
    for src in sorted(sources, key=lambda s: (s.day, s.session_id)):
        if not start <= src.day <= end:
            continue
        try:
            pool = AR.build_pool(src.plan, set(src.asked), list(src.practice))
        except ValueError as exc:
            skipped.append(f"{src.title or 'a lesson'}: {exc}"[:200])
            continue
        w = week_of(src.day, start) if kind == "exam" else 1
        added = 0
        for k, items in pool.items():
            for item in items:
                sig = R.norm_concept(item["text"])
                if sig in seen:
                    continue
                seen.add(sig)
                labels.setdefault(k, item["concept"])
                pools.setdefault(w, {}).setdefault(k, []).append({**item, "week": w})
                added += 1
        used.append({"session": src.session_id, "day": src.day.isoformat(), "title": src.title, "kind": src.kind, "questions": added})
    weights = concept_weights(labels, stats, flagged, mock if kind == "exam" else {})
    wmap = {w.key: w for w in weights}
    chosen: list[dict] = []
    sections: list[dict] = []
    if kind == "mock":
        flat = pools.get(1, {})
        picked, info = AR.select_set(asked_n, [wmap[k] for k in flat], flat, seed)
        chosen = [{**q, "section": SECTION_DEFAULT["mock"], "week": None} for q in spread_types(picked)]
        sections = [{"title": SECTION_DEFAULT["mock"], "questions": len(chosen)}]
        concepts = info["concepts"]
    else:
        quotas = week_quotas(asked_n, {w: sum(len(v) for v in p.values()) for w, p in pools.items()})
        concepts = []
        for w in sorted(quotas):
            if quotas[w] <= 0:
                continue
            pw = pools[w]
            picked, info = AR.select_set(quotas[w], [wmap[k] for k in pw], pw, f"{seed}:w{w}")
            title = f"Week {w}"
            chosen += [{**q, "section": title, "week": w} for q in spread_types(picked)]
            sections.append({"title": title, "questions": len(picked), "from": (start + timedelta(days=7 * (w - 1))).isoformat(),
                             "to": min(end, start + timedelta(days=7 * w - 1)).isoformat()})
            concepts += info["concepts"]
    for pos, q in enumerate(chosen):
        q["position"] = pos
    record = {"kind": kind, "requested": asked_n, "chosen": len(chosen), "shortfall": max(0, asked_n - len(chosen)), "cycle_from": start.isoformat(), "cycle_to": end.isoformat(),
              "lessons": used, "sections": sections, "skipped_lessons": skipped, "formats": sorted({q["type"] for q in chosen}),
              "concepts": sorted(({"concept": c["concept"], "weight": c["weight"], "rate": c["rate"], "why": c["why"], "questions": c["questions"]} for c in concepts if c["questions"]),
                                 key=lambda c: (-c["weight"], c["concept"]))}
    return chosen, record


# ------------------------------------------------------------------ scoring
@dataclass(frozen=True)
class Scored:
    total: int
    answered: int
    skipped: int            # questions not answered at all (skipped, or never reached)
    correct: int
    score: float            # per cent of ALL the questions, 1 decimal
    passed: bool
    sections: dict          # section -> {correct, total}
    concepts: dict          # concept -> {answers, correct, total}
    wrong: tuple            # ids of the questions answered wrongly
    marks: dict             # question id -> True/False for every question that was answered


def score_attempt(questions: list[TQuestion], answers: dict[int, str | None], pass_mark: int) -> Scored:
    """Every answer is marked here, against the question's marking rule, so a stored mark can never disagree with the rule. An unanswered question counts as wrong."""
    total = len(questions)
    correct = answered = 0
    sections: dict[str, dict] = {}
    concepts: dict[str, dict] = {}
    wrong: list[int] = []
    marks: dict[int, bool] = {}
    for q in questions:
        sec = sections.setdefault(q.section, {"correct": 0, "total": 0})
        con = concepts.setdefault(q.concept, {"answers": 0, "correct": 0, "total": 0})
        sec["total"] += 1
        con["total"] += 1
        ans = answers.get(q.id)
        if ans is None:
            continue
        answered += 1
        ok = AR.mark(q, ans)
        marks[q.id] = ok
        con["answers"] += 1
        if ok:
            correct += 1
            sec["correct"] += 1
            con["correct"] += 1
        else:
            wrong.append(q.id)
    score = round(correct * 100 / total, 1) if total else 0.0
    return Scored(total, answered, total - answered, correct, score, bool(total) and correct * 100 >= int(pass_mark) * total, sections, concepts, tuple(wrong), marks)


def pc(ok: int, n: int) -> str:
    return f"{int(round(ok * 100 / n))}%" if n else "no answers"


# ------------------------------------------------------------------ what the group learns
@dataclass(frozen=True)
class Final:
    """The attempt that counts for one learner: the best one (a retake never lowers a learner's result)."""
    learner: int
    attempt_id: int
    username: str | None
    score: float
    passed: bool
    seconds: int | None
    submitted_at: datetime | None
    answers: dict           # question id -> answer or None


def pick_finals(attempts: list[Final]) -> list[Final]:
    best: dict[int, Final] = {}
    for a in attempts:
        cur = best.get(a.learner)
        if cur is None or (a.score, -(a.seconds or 10 ** 9), -a.attempt_id) > (cur.score, -(cur.seconds or 10 ** 9), -cur.attempt_id):
            best[a.learner] = a
    return sorted(best.values(), key=lambda f: f.learner)


@dataclass
class TestReview:
    __test__ = False
    questions: dict[int, AR.QStat]
    concepts: dict[str, dict]            # label -> {answers, correct, who}
    weak: list[tuple[str, int, int, int]]  # (concept, answers, correct, learners), weakest first; only where enough LEARNERS answered
    small_sample: bool
    participants: int
    completed: int
    average: float | None
    passed: int
    best: float | None
    lowest: float | None


def analyse_test(questions: list[TQuestion], finals: list[Final], *, threshold: int, min_responders: int, pass_mark: int) -> TestReview:
    """Aggregates over each learner's counting attempt. A concept is weak for the group only when at least `min_responders` different learners answered on it and
    fewer than `threshold` per cent of the answers were right (the Phase 3 small-sample rule), so a group of three never gets a conclusion about 'the group'."""
    qs = {q.id: q for q in questions}
    stats = {q.id: AR.QStat(q.id, q.concept, q.text) for q in questions}
    concepts: dict[str, dict] = {}
    completed = 0
    for f in finals:
        done = 0
        for qid, ans in f.answers.items():
            q = qs.get(qid)
            if q is None or ans is None:
                continue
            done += 1
            ok = AR.mark(q, ans)
            st = stats[qid]
            st.answers += 1
            st.correct += 1 if ok else 0
            if not ok:
                st.wrong_counts[ans] = st.wrong_counts.get(ans, 0) + 1
            c = concepts.setdefault(q.concept, {"answers": 0, "correct": 0, "who": set()})
            c["answers"] += 1
            c["correct"] += 1 if ok else 0
            c["who"].add(f.learner)
        completed += 1 if done >= len(questions) and questions else 0
    weak = sorted(((c, v["answers"], v["correct"], len(v["who"])) for c, v in concepts.items() if len(v["who"]) >= min_responders and v["correct"] * 100 < threshold * v["answers"]),
                  key=lambda t: (t[2] / t[1], -t[1], t[0]))
    scores = [f.score for f in finals]
    return TestReview(stats, concepts, weak, len(finals) < min_responders, len(finals), completed, round(sum(scores) / len(scores), 1) if scores else None,
                      sum(1 for f in finals if f.passed), max(scores) if scores else None, min(scores) if scores else None)


def review_record(rv: TestReview, requested: int, started: int, kind: str, pass_mark: int) -> dict:
    """The aggregate stored on the test and shown on the dashboard. No learner appears."""
    return {"kind": kind, "tapped": requested, "started": started, "participants": rv.participants, "completed": rv.completed, "average": rv.average, "best": rv.best, "lowest": rv.lowest,
            "passed": rv.passed, "pass_mark": pass_mark, "small_sample": rv.small_sample,
            "concepts": [{"concept": c, "answers": v["answers"], "correct": v["correct"], "learners": len(v["who"])} for c, v in sorted(rv.concepts.items())],
            "weak": [{"concept": c, "answers": n, "correct": ok, "learners": w} for c, n, ok, w in rv.weak],
            "questions": [{"id": s.id, "concept": s.concept, "answers": s.answers, "correct": s.correct} for s in rv.questions.values()]}


def ranking(finals: list[Final]) -> list[tuple[int, Final]]:
    """(rank, attempt): the higher score first, then the quicker. Learners with the same score and the same time share a rank (1, 2, 2, 4)."""
    order = sorted(finals, key=lambda f: (-f.score, f.seconds if f.seconds is not None else 10 ** 9, f.learner))
    out: list[tuple[int, Final]] = []
    for i, f in enumerate(order):
        if i and (f.score, f.seconds) == (order[i - 1].score, order[i - 1].seconds):
            out.append((out[-1][0], f))
        else:
            out.append((i + 1, f))
    return out


def rank_of(ranked: list[tuple[int, Final]], learner: int) -> tuple[int, int] | None:
    for r, f in ranked:
        if f.learner == learner:
            return r, len(ranked)
    return None


def leaderboard_label(f: Final, mode: str) -> str:
    """'names' shows the learner's Telegram username when they have one; 'ranks' shows no name at all. Only a score is ever shown beside it."""
    if mode == "names" and f.username:
        return "@" + f.username.lstrip("@")
    return LEARNER_UNKNOWN if mode == "names" else ""


# ------------------------------------------------------------------ what people read
def _bul(items: list[str]) -> str:
    return "\n".join(f"\u2022 {esc(i)}" for i in items)


def when_text(start: datetime, tz: str) -> str:
    """'Saturday 14 November at 10:00' in the group's own time."""
    local = start.astimezone(ZoneInfo(tz))
    return f"{local:%A} {local.day} {local:%B} at {local:%H:%M}"


def until_text(moment: datetime, tz: str) -> str:
    local = moment.astimezone(ZoneInfo(tz))
    return f"{local:%A} {local.day} {local:%B} at {local:%H:%M}"


def length_text(kind: str, n: int, minutes: int) -> str:
    return f"{n} question{'s' if n != 1 else ''}, {minutes} minutes" + (", in sections" if kind == "exam" else ", in mixed formats")


def announce_text(*, which: str, kind: str, start: datetime, closes: datetime, tz: str, n: int, minutes: int, pass_mark: int) -> str:
    label = LABELS[kind]
    soon = which == "ann1"
    head = f"<b>{esc(label)} in about an hour</b>" if soon else f"<b>{esc(label)}: {esc(when_text(start, tz))}</b>"
    covers = ("It covers this week\u2019s lessons, with the most practice on the ideas we find hardest." if kind == "mock"
              else "It covers all the lessons of this cycle, with the mock test results taken into account.")
    out = [head, (f"The {LABELS_LOWER[kind]} opens at {esc(when_text(start, tz).split(' at ')[1])}." if soon else f"The {LABELS_LOWER[kind]} opens on {esc(when_text(start, tz))}.")
           + f" It has {esc(length_text(kind, n, minutes))}, and you need {pass_mark}% to pass."]
    out.append(covers)
    out.append("You take it privately with me, in a chat. When it opens I will post a button here: tap it, press <b>Start</b> if Telegram asks, and the first question arrives. "
               f"Your own clock begins when you start and runs for {minutes} minutes. The group is not closed, so you can chat as usual, but please do your own work.")
    out.append(f"If you cannot take it at the opening time, you may start it at any time until <b>{esc(until_text(closes, tz))}</b>.")
    return "\n\n".join(out)


def open_text(*, kind: str, closes: datetime, tz: str, n: int, minutes: int, pass_mark: int, retake: bool) -> str:
    out = [f"<b>The {esc(LABELS_LOWER[kind])} is open</b>",
           f"{esc(length_text(kind, n, minutes))}. You need {pass_mark}% to pass. Your clock runs for {minutes} minutes from the moment you press Start.",
           "Tap the button below to take it from me in a private chat. If you have not used the bot before, Telegram shows a <b>Start</b> button there: press it once and the first question comes straight to you.",
           f"You can start at any time until <b>{esc(until_text(closes, tz))}</b>. " + ("You have one attempt." if not retake else "Your teacher has allowed a second attempt."),
           "Your result arrives privately; the group sees only a summary and the leaderboard."]
    return "\n\n".join(out)


def cancel_text(kind: str, start: datetime, tz: str) -> str:
    return f"<b>The {esc(LABELS_LOWER[kind])} planned for {esc(when_text(start, tz))} has been cancelled.</b>\nThere is nothing to do. If a new date is set, I will announce it here."


def moved_text(kind: str, start: datetime, closes: datetime, tz: str) -> str:
    return (f"<b>The {esc(LABELS_LOWER[kind])} has moved to {esc(when_text(start, tz))}.</b>\nIt stays open until {esc(until_text(closes, tz))}. "
            "I will remind you a day and an hour before.")


def extended_text(kind: str, closes: datetime, tz: str) -> str:
    return f"<b>The {esc(LABELS_LOWER[kind])} stays open until {esc(until_text(closes, tz))}.</b>\nIf you have not taken it yet, tap the button in the message above."


def intro_text(*, kind: str, n: int, minutes: int, pass_mark: int, sections: list[str], returning: bool, done: int, left_seconds: int) -> str:
    if returning:
        return (f"<b>Welcome back.</b> You have answered {done} of {n} questions of the {esc(LABELS_LOWER[kind])}. Your clock is still running: "
                f"<b>{esc(left_text(left_seconds))}</b> left. Carry on from here.")
    out = [f"<b>{esc(LABELS[kind])}</b>\n{esc(length_text(kind, n, minutes))}. You need {pass_mark}% to pass."]
    if kind == "exam" and sections:
        out.append("<b>Sections</b>\n" + _bul(sections))
    out.append(f"Your clock starts <b>now</b> and runs for {minutes} minutes. Every message shows the time you have left. Tap an option, or type your answer when the question asks you to. "
               "You can answer each question once, and you can skip one. You may stop and open the same button again: the clock keeps running while you are away. "
               "When the time is up, what you have answered is handed in and the rest counts as not answered.")
    return "\n\n".join(out)


def left_text(seconds: int) -> str:
    m = (max(0, seconds) + 59) // 60
    return "less than a minute" if seconds < 60 else f"{m} minute{'s' if m != 1 else ''}"


def question_text(pos: int, total: int, q: TQuestion, left_seconds: int, with_section: bool) -> str:
    how = "Tap your answer." if q.options else "Type your answer and send it."
    sec = f" \u00b7 {esc(q.section)}" if with_section and q.section else ""
    return (f"<b>Question {pos + 1} of {total}</b>{sec} \u00b7 {esc(AR.TYPE_LABELS.get(q.type, q.type))} \u00b7 {esc(left_text(left_seconds))} left\n\n"
            f"{esc(q.text)}\n\n<i>{how}</i>")


def answered_text(pos: int, total: int, q: TQuestion, answer: str | None) -> str:
    mine = "<i>skipped</i>" if answer is None else esc(answer)
    return f"<b>Question {pos + 1} of {total}</b>\n\n{esc(q.text)}\n\nYour answer: {mine} \u2713"


def score_line(kind: str, s: Scored, pass_mark: int, seconds: int | None) -> str:
    verdict = f"You passed (the pass mark is {pass_mark}%)." if s.passed else f"That is below the pass mark of {pass_mark}%."
    took = f" You took {esc(left_text(seconds))}." if seconds is not None else ""
    return f"<b>Your score: {s.correct} of {s.total} ({pc(s.correct, s.total)})</b>\n{verdict}{took}"


def breakdown_text(s: Scored, threshold: int, kind: str) -> str:
    out = []
    if len({k for k in s.sections}) > 1:
        out.append("<b>By section</b>\n" + "\n".join(f"\u2022 {esc(k)}: {v['correct']}/{v['total']} ({pc(v['correct'], v['total'])})" for k, v in s.sections.items()))
    if s.concepts:
        lines = [f"\u2022 {esc(c)}: {v['correct']}/{v['total']} ({pc(v['correct'], v['total'])})" + (" \u2013 revise this" if v["correct"] * 100 < threshold * v["total"] else "")
                 for c, v in sorted(s.concepts.items())]
        out.append("<b>By idea</b>\n" + "\n".join(lines))
    return "\n\n".join(out)


def finished_text(kind: str, s: Scored, pass_mark: int, seconds: int | None, threshold: int, instant: bool, release_note: str) -> str:
    head = f"<b>That is the whole {esc(LABELS_LOWER[kind])}.</b> You answered {s.answered} of {s.total} questions" + (f" and left {s.skipped} unanswered" if s.skipped else "") + "."
    if not instant:
        return f"{head}\n\nYour answers are handed in. {esc(release_note)}"
    return "\n\n".join([head, score_line(kind, s, pass_mark, seconds), breakdown_text(s, threshold, kind), esc(release_note)]).replace("\n\n\n\n", "\n\n")


def timeup_text(kind: str, s: Scored, pass_mark: int, threshold: int, instant: bool, release_note: str, stopped: bool) -> str:
    head = ("<b>The test was stopped by your teacher.</b>" if stopped else "<b>Time is up.</b>") + f" What you had answered ({s.answered} of {s.total} questions) has been handed in."
    if not instant:
        return f"{head}\n\n{esc(release_note)}"
    return "\n\n".join(x for x in [head, score_line(kind, s, pass_mark, None), breakdown_text(s, threshold, kind), esc(release_note)] if x)


def release_note(tz: str, released_at: datetime | None, auto: bool, closes: datetime) -> str:
    if released_at is not None:
        return "Your full result, with an explanation of every answer, is on its way."
    if auto:
        return f"Your full result, with an explanation of every answer, arrives privately after the test closes ({until_text(closes, tz)})."
    return "Your full result, with an explanation of every answer, arrives privately when your teacher releases the results."


CLOSED_TEXT = "This test has closed, so it can no longer be started."
CANCELLED_TEXT = "This test has been cancelled."
UNKNOWN_TEXT = "I could not find that test. Please use the button in the group."
NOT_MEMBER_TEXT = "This test belongs to the MAY LEARNOL group, and I could not see you as a member of it."
ALREADY_TEXT = "You have already taken this test. Your full result arrives privately when the results are released."
USE_BUTTONS_TEXT = "For this question please tap one of the options under it."
TOO_LONG_TEXT = f"That answer is too long. Please keep it under {AR.ANSWER_MAX} characters and send it again."
STALE_TEXT = "That question has already been answered."


def not_open_text(kind: str, start: datetime, tz: str) -> str:
    return f"The {LABELS_LOWER[kind]} is not open yet. It opens on {when_text(start, tz)}. Please tap the button again then."


def private_report_text(*, kind: str, label: str, s: Scored, pass_mark: int, seconds: int | None, questions: dict[int, TQuestion], answers: dict[int, str | None],
                        threshold: int, place: tuple[int, int] | None, show_place: bool, mocks: list[tuple[date, float]], strong: list[str], weak: list[str]) -> str:
    """One learner's own result. Their name is not in it and nobody else sees it. The examination report adds the strengths, the ideas to revise and how the mock tests went."""
    out = [f"<b>{esc(LABELS[kind])}: {esc(label)}</b>", score_line(kind, s, pass_mark, seconds)]
    if show_place and place:
        out.append(f"Your place: {place[0]} of {place[1]} learner{'s' if place[1] != 1 else ''} who took it.")
    out.append(breakdown_text(s, threshold, kind))
    if kind == "exam":
        if strong:
            out.append("<b>Your strengths</b>\n" + _bul(strong))
        out.append("<b>What to work on</b>\n" + (_bul(weak) if weak else "No idea fell below the threshold. Keep it up."))
        if mocks:
            line = ", ".join(f"{d.day} {d:%B}: {round(m)}%" for d, m in mocks)
            trend = ""
            if len(mocks) >= 2:
                trend = (" Your mock tests were improving." if mocks[-1][1] > mocks[0][1] else " Your mock tests were steady." if mocks[-1][1] == mocks[0][1] else " Your latest mock test was lower than your first.")
            out.append(f"<b>Your mock tests this cycle</b>\n{esc(line)}.{esc(trend)}")
    wrong = [questions[q] for q in s.wrong if q in questions]
    unanswered = [q for q in questions.values() if answers.get(q.id) is None]
    review = wrong + (unanswered if kind == "exam" else [])
    if review:
        parts = ["<b>Look again at these</b>"]
        for q in review[:25]:
            given = answers.get(q.id)
            lines = [f"<b>{esc(q.text)}</b>", "You wrote: " + (esc(given) if given is not None else "<i>no answer</i>"), f"Correct answer: <b>{esc(q.correct)}</b>"]
            if q.marking_rule in ("accepted", "exact") and q.accepted:
                lines.append("Also accepted: " + esc("; ".join(q.accepted[:3])))
            why = AR.why_wrong(q, given)
            if why:
                lines.append(esc(why))
            if q.examples:
                lines.append("More examples: " + esc("; ".join(q.examples[:2])))
            parts.append("\n".join(lines))
        if len(review) > 25:
            parts.append(f"And {len(review) - 25} more. Ask your teacher for the full list.")
        out.append("\n\n".join(parts))
    elif s.answered:
        out.append("Every answer you gave was right. Excellent work.")
    return "\n\n".join(x for x in out if x)


def group_summary_text(*, kind: str, label: str, rv: TestReview, requested: int, pass_mark: int, threshold: int, min_responders: int, missed: list[TQuestion],
                       ranked: list[tuple[int, Final]], mode: str, size: int) -> str:
    """The group's summary and leaderboard: aggregates with their counts, and a score beside a name (never a mistake beside one)."""
    out = [f"<b>{esc(LABELS[kind])} results: {esc(label)}</b>"]
    if rv.participants == 0:
        return "\n\n".join(out + [f"No one handed in answers ({requested} tapped the button), so there is nothing to report."])
    out.append(f"{rv.participants} learner{'s' if rv.participants != 1 else ''} took it; {rv.completed} answered every question.")
    if rv.small_sample:
        out.append(f"Fewer than {min_responders} learners took it, so treat these figures as a rough guide.")
    line = f"Average score: {round(rv.average)}% ({rv.participants} learner{'s' if rv.participants != 1 else ''})."
    if rv.best is not None:
        line += f" Highest {round(rv.best)}%, lowest {round(rv.lowest)}%."
    out.append(line)
    out.append(f"Passed (pass mark {pass_mark}%): {rv.passed} of {rv.participants}.")
    if rv.weak:
        out.append("<b>Ideas to revise</b>\n" + "\n".join(f"\u2022 {esc(c)}: {R.fmt_rate(ok, n)} ({w} learners)" for c, n, ok, w in rv.weak) + "\nWe will come back to these in the lessons that follow.")
    elif rv.small_sample:
        out.append("With so few learners I cannot say which ideas the group should revise. Each learner has their own corrections in their private result.")
    else:
        out.append(f"No idea fell below {threshold}%. Well done.")
    if missed:
        parts = ["<b>The questions most people missed</b>"]
        for q in missed:
            st = rv.questions[q.id]
            lines = [f"<b>{esc(q.text)}</b>", f"Correct answer: <b>{esc(q.correct)}</b>. {R.fmt_rate(st.correct, st.answers)}."]
            why = AR.why_wrong(q, max(st.wrong_counts.items(), key=lambda kv: (kv[1], kv[0]))[0]) if st.wrong_counts else q.explanation
            if why:
                lines.append(esc(why))
            parts.append("\n".join(lines))
        out.append("\n\n".join(parts))
    if mode != "off" and ranked:
        rows = []
        for rank, f in ranked[:max(1, size)]:
            who = leaderboard_label(f, mode)
            rows.append(f"{rank}. " + (f"{esc(who)} \u2013 " if who else "") + f"{round(f.score)}%")
        out.append("<b>Leaderboard</b>\n" + "\n".join(rows) + (f"\nand {len(ranked) - size} more." if len(ranked) > size else ""))
    out.append("Everyone who took part has received a private result.")
    return "\n\n".join(out)


# ------------------------------------------------------------------ the preflight
@dataclass(frozen=True)
class TestFacts:
    __test__ = False
    kind: str
    timezone_valid: bool
    enabled: bool                    # a time is set (and, for the examination, a first date) and the kind is switched on
    paused: bool
    bot: str = "ok"                  # ok | <a group_rules state> | unknown
    bot_detail: str = ""
    webhook: str = "n/a"             # ok | errors | missing_updates | n/a | unknown
    webhook_detail: str = ""
    content: str = "none"            # ready | none | short | draft
    content_detail: str = ""
    clash: str = ""                  # another test on the same local day
    window_ok: bool = True


ALERTS = {
    "schedule": ("test_schedule_invalid", "critical"),
    "bot": ("test_bot_cannot_run", "critical"),
    "webhook": ("test_webhook_errors", "critical"),
    "content": ("test_content_missing", "critical"),
    "clash": ("test_clash", "warning"),
}


def evaluate_test(f: TestFacts) -> list[Check]:
    out: list[Check] = []

    def add(id_: str, status: str, detail: str, name: str) -> None:
        out.append(Check(id_, status, detail, name))

    label = LABELS_LOWER[f.kind]
    if not f.timezone_valid:
        add("schedule", "fail", "The group has no valid timezone, so the test cannot be timed.", "Timezone and schedule")
    elif not f.enabled:
        add("schedule", "skip", f"The {label} is switched off for this group (no time is set).", "Timezone and schedule")
    elif not f.window_ok:
        add("schedule", "fail", "The window closes before the test opens.", "Timezone and schedule")
    else:
        add("schedule", "pass", "Timezone, opening time and window are valid.", "Timezone and schedule")
    if not f.enabled or not f.timezone_valid:
        return out
    add("paused", "fail" if f.paused else "pass", "Tests are paused, so nothing will be announced or opened until they are resumed." if f.paused else "Tests are on.", "Not paused")
    if f.bot == "ok":
        add("bot", "pass", "The bot is an admin of the group with the rights it needs.", "Bot ready in the group")
    elif f.bot == "unknown":
        add("bot", "warn", f"Telegram could not be asked about the bot's rights. {f.bot_detail}".strip(), "Bot ready in the group")
    else:
        add("bot", "fail", f"The bot cannot post the announcements in the group. {f.bot_detail}".strip(), "Bot ready in the group")
    if f.webhook == "missing_updates":
        add("webhook", "fail", f.webhook_detail or "The webhook does not deliver messages and button presses, so no one could take the test.", "Bot receiving answers")
    elif f.webhook == "errors":
        add("webhook", "warn", f"Telegram reports problems delivering updates. {f.webhook_detail}".strip(), "Bot receiving answers")
    elif f.webhook == "unknown":
        add("webhook", "warn", "The webhook state could not be read.", "Bot receiving answers")
    else:
        add("webhook", "pass", "Answers reach the bot.", "Bot receiving answers")
    content = {"ready": ("pass", f.content_detail or "The questions are ready."), "short": ("warn", f.content_detail),
               "draft": ("fail", f.content_detail or f"The questions are not ready, so the {label} will not open."),
               "none": ("fail", f"There is no test with questions for this day, so the {label} cannot open.")}
    st, detail = content.get(f.content, content["none"])
    add("content", st, detail, "Questions ready and approved")
    if f.clash:
        add("clash", "warn", f.clash, "No clash")
    return out


def alert_for(check: Check) -> tuple[str, str] | None:
    if check.status in ("pass", "skip") or check.id not in ALERTS:
        return None
    t, on_fail = ALERTS[check.id]
    return t, on_fail if check.status == "fail" else "warning"


def alert_types() -> list[str]:
    return [v[0] for v in ALERTS.values()]

