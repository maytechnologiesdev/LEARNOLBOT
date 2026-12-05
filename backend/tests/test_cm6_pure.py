"""Phase 6 tests: Sound of the Day (the channel post with audio, the interactive group lesson, the cut-off lesson that resumes). Stdlib only.
Run: python tests/_mini_runner.py tests.test_cm6_pure   (from backend/, PYTHONPATH=.:..)

The lesson runs against an in-memory repository and a fake Telegram, and every step goes through the REAL job engine (app.cm.jobs.run_due) and
the REAL Phase 3 session engine, so a lesson is announced, taught with audio, assessed, cut off, saved and resumed exactly as in production.
The SQL in sound_store.py is covered by tests/test_cm6_db.py (needs Postgres)."""
import asyncio
import copy
import re
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from jinja2 import DictLoader, Environment

from app.cm import channel_content as cc
from app.cm import channel_posts as cp
from app.cm import channel_rules as CR
from app.cm import class_rules as K
from app.cm import health, jobs, roles
from app.cm import session_flow as flow
from app.cm import session_rules as R
from app.cm import sound_content as sc
from app.cm import sound_flow as sf
from app.cm import sound_rules as SR
from tests.test_cm0_pure import Alerts
from tests.test_cm3_pure import G, TelegramBadRequest, _cm
from tests.test_cm4_pure import DAY, ClassMem, Gw4, utc

BACKEND = Path(__file__).resolve().parent.parent
flow.PIECE_PAUSE_SECONDS = 0


def run(c):
    return asyncio.run(c)


def sound(**over):
    c = copy.deepcopy(sc.SAMPLE_SOUND)
    c.update(over)
    return c


def with_audio(c=None, words=("think", "thin", "thumb")):
    c = c or sound()
    c["audio_file_ids"] = {"sound": "FILE-SOUND", **{w: f"FILE-{w.upper()}" for w in words}}
    return c


# ================================================================ the content
def test_a_complete_sound_is_accepted_and_the_gaps_are_reported_as_warnings_not_blocks():
    r = sc.check_sound(sound())
    assert r.blocking == [] and r.uncertain == []
    assert any("no audio for the sound itself" in w for w in r.warnings) and any("example words have no audio" in w for w in r.warnings)
    assert sc.check_sound(with_audio()).warnings == ["4 of 7 example words have no audio"]      # the sound has audio now; four example words still have none


def test_what_a_lesson_needs_is_blocked_until_it_is_there():
    assert any("name" in b for b in sc.check_sound(sound(name="")).blocking)
    assert any("kind must be vowel or consonant" in b for b in sc.check_sound(sound(kind="")).blocking)
    assert any("voiced or voiceless" in b for b in sc.check_sound(sound(voicing="")).blocking)
    assert any("at least 3 example words" in b for b in sc.check_sound(sound(example_words_by_position={"initial": ["think"]})).blocking)
    assert any("at least 3 assessment questions" in b for b in sc.check_sound(sound(assessment_questions=sound()["assessment_questions"][:2])).blocking)
    no_ex = sound(exercises=[e for e in sound()["exercises"] if e["concept"] != "errors"])
    assert any("common errors' needs at least one exercise question" in b for b in sc.check_sound(no_ex).blocking)
    bad_q = sound()
    bad_q["exercises"][0]["questions"][0]["correct"] = "Nowhere"
    assert sc.check_sound(bad_q).blocking                                       # the Phase 3 question rules apply to every question
    wrong_concept = sound()
    wrong_concept["assessment_questions"][0]["concept"] = "grammar"
    assert any("concept must be one of" in b for b in sc.check_sound(wrong_concept).blocking)


def test_an_idea_with_nothing_to_teach_is_left_out_not_invented():
    bare = sound(confusable_sounds=[], differences="", common_errors=[])
    assert sc.taught_concepts(sc.clean_sound(bare)) == ["making", "words"]
    bare["assessment_questions"] = [q for q in bare["assessment_questions"] if q["concept"] in ("making", "words")] + \
        [{"concept": "words", "type": "true_or_false", "text": "Think starts with /θ/.", "correct": "True", "explanation": "It does."}]
    lesson = sc.to_lesson(bare)
    assert [s["title"] for s in lesson["sections"]] == ["Making the sound", "Hearing it in words"]


def test_a_sound_is_identified_by_its_ipa_so_theta_and_eth_are_different_and_slashes_do_not_matter():
    assert sc.sound_key("/θ/") != sc.sound_key("/ð/") and sc.sound_key("/θ/") == sc.sound_key(" θ ") == sc.sound_key("[θ]") == "θ"
    assert sc.sound_key("", "Short a") == cc.norm_key("Short a")
    assert cc.key_of("sound", sc.clean_sound(sound())) == "θ" and cc.key_of("idiom", cc.clean_idiom({"idiom": "Piece of cake"})) == cc.norm_key("Piece of cake", "idiom")


def test_the_form_round_trips_and_invalid_json_is_reported_instead_of_dropped():
    c = sc.clean_sound(with_audio())
    form = sc.to_form(c)
    assert "sound_kind" in form and "kind" not in form and form["audio_file_ids"].startswith("sound: FILE-SOUND")
    assert sc.clean_sound(sc.from_form(form)) == c
    form["exercises"] = "[{oops"
    try:
        sc.from_form(form)
        raise AssertionError("invalid JSON must raise")
    except ValueError as exc:
        assert "exercises" in str(exc).lower() and "json" in str(exc).lower()
    assert cc.to_form("sound", c) == sc.to_form(c) and cc.head_of("sound", c) == "Voiceless th"


def test_the_lesson_is_a_valid_phase_4_lesson_with_the_audio_kept_after_validation():
    lesson = sc.to_lesson(with_audio())
    assert K.validate_lesson({k: lesson[k] for k in ("topic", "intro", "objectives", "understand", "sections", "assessment")})   # accepted again as it stands
    names = [c["name"] for s in lesson["sections"] for c in s["concepts"]]
    assert names[0] == "/θ/ how it is made" and len(set(names)) == 4
    making = lesson["sections"][0]["concepts"][0]
    assert making["audio"] == [{"audio": "FILE-SOUND", "caption": "Voiceless th /θ/"}]
    words = lesson["sections"][1]["concepts"][0]
    assert [a["audio"] for a in words["audio"]] == ["FILE-THINK", "FILE-THIN", "FILE-THUMB"]
    assert all(q["concept"] in names for q in lesson["assessment"]) and len(lesson["assessment"]) == 3
    plan = K.assemble(lesson, None)
    last = plan["sections"][-1]
    assert all(c.get("quiz_only") and len(c["questions"]) == 1 for c in last["concepts"]) and len(last["concepts"]) == 3        # the assessment closes the lesson
    taught = [c["name"] for s in plan["sections"][:-1] for c in s["concepts"]]
    assert len(taught) == len(set(taught)) == 4 and all(c["questions"] for s in plan["sections"][:-1] for c in s["concepts"])


def test_nothing_typed_by_an_admin_can_inject_markup_into_the_group():
    c = sound(name="<b>Voiceless</b> th", production="Put the tongue <script>x</script> between the teeth.")
    lesson = sc.to_lesson(c)
    text = lesson["sections"][0]["concepts"][0]["explanation"]
    assert "<script>" not in text and "&lt;script&gt;" in text and "&lt;b&gt;Voiceless" in lesson["intro"] + lesson["topic"] + text


def test_an_unfinished_sound_cannot_be_taught():
    try:
        sc.to_lesson(sound(production=""))
        raise AssertionError("must not build")
    except ValueError as exc:
        assert "cannot be taught yet" in str(exc)


# ================================================================ the channel post
def test_the_channel_post_has_six_parts_audio_and_a_quick_poll():
    plan = cp.build_parts("sound", with_audio(), 120)
    assert cp.parts_total(plan) == 6 == CR.ACTIVITIES["sound"].parts
    kinds = [(p.part_no, p.piece_no, p.kind) for p in plan]
    assert kinds[0] == (1, 1, "audio") and kinds[-1] == (6, 1, "poll")                    # the sound itself plays in part 1; the poll closes the post
    assert [p.payload["audio"] for p in plan if p.part_no == 3 and p.kind == "audio"] == ["FILE-THINK", "FILE-THIN", "FILE-THUMB"]
    assert [cp.title_of("sound", n) for n in range(1, 7)][2] == "Words with the sound"
    poll = plan[-1].payload
    assert poll["options"][poll["correct_option_id"]] == "True" and len(poll["question"]) <= 300
    assert "@maylearnol" in " ".join(p.text for p in plan if p.part_no == 5)


def test_without_audio_the_post_still_goes_out_in_six_parts_with_no_audio_message():
    plan = cp.build_parts("sound", sound(), 120)
    assert cp.parts_total(plan) == 6 and not [p for p in plan if p.kind == "audio"] and plan[0].kind == "text"


def test_every_message_fits_telegram_and_the_html_is_safe():
    c = with_audio(sound(production="Tongue. " * 400, name="A <i>b</i> & c"))
    for p in cp.build_parts("sound", c, 120):
        if p.kind == "text":
            assert len(p.text) <= 4096, len(p.text)
            assert re.sub(r"</?(b|i)>", "", p.text).count("<") == 0, p.text[:120]                    # only our own <b> and <i> remain; the admin's markup was escaped
            assert "<i>b</i>" not in p.text
        if p.kind == "audio":
            assert len(p.text) <= cp.CAPTION_MAX


def test_the_audio_of_a_post_is_capped():
    many = {"initial": [f"w{i}" for i in range(8)], "medial": [f"m{i}" for i in range(8)], "final": [f"f{i}" for i in range(8)]}
    c = with_audio(sound(example_words_by_position=many), words=[w for ws in many.values() for w in ws])
    assert len([p for p in cp.build_parts("sound", c, 120) if p.kind == "audio"]) <= sc.MAX_AUDIO_PIECES


def test_the_phase_1_pipeline_treats_a_sound_like_any_activity():
    a = CR.ACTIVITIES["sound"]
    assert (a.time_key, a.pause_key, a.parts) == ("schedule.channel.sound_of_day", "channel.sound_of_day.paused", 6) and CR.SOUND_SLOT is a
    assert cc.KINDS == ("word", "idiom", "sound") and set(cc.VERIFIED_FIELDS["sound"]) == {"ipa", "production", "example_words_by_position"}
    assert cc.check("sound", sound()).blocking == [] and cc.check("idiom", {}).blocking
    assert cc.audio_of("sound", with_audio()) == "FILE-SOUND" and cc.audio_of("word", {}, "F") == "F"
    from app.cm.constants import DEFAULT_SETTINGS
    assert DEFAULT_SETTINGS["channel.sound_of_day.paused"] is False and DEFAULT_SETTINGS["schedule.channel.sound_of_day"] == "13:00"


def test_a_sound_publishes_through_the_phase_1_pipeline_at_one_in_six_parts_with_its_audio_and_poll():
    from tests.test_cm1_flow_pure import World
    w = World()
    content = with_audio()
    sid = w.repo.add("sound", content, audio="FILE-SOUND")
    w.until("11:59")
    assert w.gw.sent == []                                                              # 13:00 in Lagos is 12:00 UTC: nothing before it
    w.until("12:00")
    assert [x[0] for x in w.gw.sent] == ["audio"] and w.gw.sent[0][1] == "FILE-SOUND"   # part 1 plays the sound itself, at once
    w.until("12:12")
    assert [x[0] for x in w.gw.sent] == ["audio", "text", "text", "audio", "audio", "audio", "text", "text", "poll"]
    assert [x[1] for x in w.gw.sent if x[0] == "audio"] == ["FILE-SOUND", "FILE-THINK", "FILE-THIN", "FILE-THUMB"]
    assert w.repo.item("sound", sid)["status"] == "published" and w.repo.post_rows[1]["kind"] == "sound" and w.repo.post_rows[1]["status"] == "completed"
    assert w.gw.sent[-1][0] == "poll" and w.gw.sent[-1][1] == "/θ/ is voiceless."            # the first assessment question is the channel's quick poll


def test_the_same_sound_is_not_posted_again_within_the_repetition_window_and_a_different_one_is():
    from tests.test_cm1_flow_pure import World
    w = World()
    first = w.repo.add("sound", with_audio(), audio="FILE-SOUND")
    twin = w.repo.add("sound", with_audio(sound(name="Another name for theta")), audio="FILE-SOUND")          # same IPA: the same sound
    other = w.repo.add("sound", with_audio(sound(name="Voiced th", ipa="/ð/")), audio="FILE-SOUND")
    assert w.repo.item("sound", first)["key"] == w.repo.item("sound", twin)["key"] != w.repo.item("sound", other)["key"]
    w.until("12:12")
    posted = [i for i in (first, twin, other) if w.repo.item("sound", i)["status"] == "published"]
    assert len(posted) == 1 and posted[0] in (first, other)


# ================================================================ the rules
def test_the_lesson_opens_after_the_channel_post_and_follows_the_channel_clock():
    cfg = {"preflight_lead_minutes": 60, "sound.lesson_delay_minutes": 15}
    t = SR.sound_instants(DAY, "Africa/Lagos", cfg, "13:00")
    assert t["post"] == utc("13:00") and t["start"] == utc("13:15") and t["pre"] == utc("12:15")
    assert SR.sound_instants(DAY, "Africa/Lagos", cfg, None)["start"] is None
    assert SR.sound_instants(DAY, "Africa/Lagos", {**cfg, "sound.lesson_enabled": False}, "13:00")["start"] is None


def _plan_two_sections(n=2):
    lesson = sc.to_lesson(with_audio())
    return K.assemble(lesson, None)


def test_a_finished_lesson_leaves_nothing_to_continue_and_a_cut_off_one_leaves_the_exact_place():
    plan = _plan_two_sections()
    n = len(plan["sections"])
    fin = SR.progress_after("done", plan, {"phase": "done", "sec": n, "con": 0}, carried_continuations=None, max_continuations=2)
    assert (fin.status, fin.stopped_at_section, fin.remaining, fin.completed_sections) == ("finished", None, None, n)
    cut = SR.progress_after("unfinished", plan, {"phase": "ask", "sec": 1, "con": 0, "att": 1}, carried_continuations=None, max_continuations=2)
    assert (cut.status, cut.completed_sections, cut.stopped_at_section) == ("pending", 1, 2) and cut.stopped_at_concept == "/θ/ words with the sound"
    assert [s["title"] for s in cut.remaining["sections"]][0] == "Hearing it in words" and "Making the sound" not in [s["title"] for s in cut.remaining["sections"]]
    assert SR.progress_after("unfinished", plan, {"phase": "start", "sec": 0, "con": 0}, carried_continuations=None, max_continuations=2) is None      # nothing taught
    assert SR.progress_after("missed", plan, {"phase": "start", "sec": 0, "con": 0}, carried_continuations=None, max_continuations=2) is None


def test_a_lesson_is_carried_over_a_limited_number_of_times_then_it_waits_for_an_admin():
    plan = _plan_two_sections()
    cur = {"phase": "ask", "sec": 1, "con": 0, "att": 1}
    first = SR.progress_after("unfinished", plan, cur, carried_continuations=None, max_continuations=2)
    second = SR.progress_after("unfinished", plan, cur, carried_continuations=first.continuations, max_continuations=2)
    third = SR.progress_after("unfinished", plan, cur, carried_continuations=second.continuations, max_continuations=2)
    assert [first.status, second.status, third.status] == ["pending", "pending", "dropped"] and third.continuations == 2 and third.remaining
    assert SR.progress_after("cancelled", plan, cur, carried_continuations=None, max_continuations=2).status == "cancelled"
    assert SR.progress_after("unfinished", plan, cur, carried_continuations=None, max_continuations=0).status == "pending"


def test_the_announcement_says_what_it_will_do_and_never_names_anyone():
    t = SR.announce_text(sound_label="Voiceless th /θ/", carry_topic="Sound of the Day: Short i /ɪ/", minutes=45, start_clock="13:15", cap_minutes=180, locked=False)
    assert "Voiceless th" in t and "finish the lesson we did not complete" in t and "Nothing we finished will be repeated" in t
    assert "about <b>45 minutes</b> and never more than 3 hours" in t and "Then</b> today's sound" in t
    assert "<script>" not in SR.announce_text(sound_label="<script>", carry_topic=None, minutes=30, start_clock=None, cap_minutes=180, locked=True)


def test_the_preflight_rules():
    ok = SR.SoundFacts(True, True, False, sound="ready", sound_label="/θ/", audio="present")
    assert SR.plan_status(SR.evaluate_sound(ok)) == "ready"
    assert [c.status for c in SR.evaluate_sound(SR.SoundFacts(True, False, False)) if c.id == "schedule"] == ["skip"]
    bad = {c.id: c for c in SR.evaluate_sound(replace(ok, sound="invalid", sound_detail="x", bot="not_admin", webhook="missing_updates", audio="missing", busy="Class"))}
    assert bad["content"].status == "fail" and bad["bot"].status == "fail" and bad["webhook"].status == "fail" and bad["audio"].status == "warn" and bad["busy"].status == "warn"
    assert SR.alert_for(bad["content"]) == ("sound_lesson_content_missing", "critical") and SR.alert_for(bad["audio"]) == ("sound_lesson_audio_missing", "warning")
    assert SR.alert_for(SR.evaluate_sound(ok)[0]) is None


# ================================================================ the lesson, end to end
class Gw6(Gw4):
    def __init__(self):
        super().__init__()
        self.audios, self.audio_error = [], None

    async def send_audio(self, chat_id, audio, caption):
        if self.audio_error:
            raise self.audio_error
        self._n += 1
        self.audios.append((audio, caption))
        return self._n, f"tg-{self._n}"


class SoundMem(ClassMem):
    def __init__(self):
        super().__init__(restriction=False)
        self.sounds, self.posts, self.sdays, self.progs, self.clock = {}, {}, {}, {}, "13:00"
        self.cfg["sound.paused"] = False

    def sound_clock(self, now):
        return self.clock

    def live_session(self, chat_id):
        live = self.live_sessions()
        return live[0] if live else None

    def add_sound(self, content=None, status="approved", posted=None):
        sid = len(self.sounds) + 1
        self.sounds[sid] = {"content": content or with_audio(), "status": status}
        if posted:
            self.posts[posted] = sid
        return sid

    def sound(self, sid):
        r = self.sounds.get(sid)
        return sf.SoundRecord(sid, sc.label_of(sc.clean_sound(r["content"])), r["status"], sc.clean_sound(r["content"]), sc.main_audio(r["content"])) if r else None

    def post_sound_id(self, day):
        return self.posts.get(day)

    def next_sound_id(self, day):
        return next((i for i, r in self.sounds.items() if r["status"] in ("approved", "scheduled")), None)

    def _sd(self, chat_id, day):
        return self.sdays.setdefault((chat_id, day), {"id": len(self.sdays) + 1, "chat": chat_id, "day": day, "sound": None, "carry": None, "session": None,
                                                      "announced": None, "closed": None, "outcome": "", "note": ""})

    def sound_day(self, chat_id, day):
        d = self.sdays.get((chat_id, day))
        return sf.SoundDay(d["id"], d["chat"], d["day"], d["sound"], d["carry"], d["session"], d["announced"], d["closed"], d["outcome"], d["note"]) if d else None

    def set_outcome(self, chat_id, day, outcome, note, now):                                  # noqa: D401
        d = self._sd(chat_id, day)
        d["outcome"], d["note"] = outcome, note

    def _prog(self, p):
        rem = p["remaining"]
        return sf.ProgressRecord(p["id"], p["session"], p["chat"], p["sound"], (rem or {}).get("topic") or "the earlier lesson", p["completed"], p["stopped"], p["concept"],
                                 rem, p["continuations"], p["status"], p["continued_in"])

    def pending_progress(self, chat_id):
        return next((self._prog(p) for p in self.progs.values() if p["status"] == "pending" and p["remaining"]), None)

    def progress(self, pid):
        return self._prog(self.progs[pid]) if pid in self.progs else None

    def open_lesson(self, chat_id, day, sound_id, carry_progress_id, plan, extra, title, start_at, now):
        if self.live_sessions():
            raise flow.SessionBlocked("another session is live")
        self._id += 1
        st = {**R.session_settings(self.cfg, "sound"), **extra}
        s = flow.SessionInfo(self._id, chat_id, "sound", day, "scheduled", title, plan, {"phase": "start", "sec": 0, "con": 0, "att": 1}, 0, 0, st, None, False, "", "system")
        self.sessions[s.id] = s
        d = self._sd(chat_id, day)
        d.update(sound=sound_id, carry=carry_progress_id, session=s.id, outcome="", closed=None, announced=None)
        if carry_progress_id is not None:
            self.progs[carry_progress_id].update(status="continued", continued_in=s.id)
        flow.enqueue_start(self, s.id, chat_id, day, start_at)
        return s.id

    def mark_announced(self, chat_id, day, now):
        self._sd(chat_id, day)["announced"] = now

    def unclosed_lessons(self):
        return [(self.sound_day(d["chat"], d["day"]), self.sessions[d["session"]]) for d in self.sdays.values()
                if d["session"] and d["closed"] is None and self.sessions[d["session"]].status in ("done", "unfinished", "cancelled")]

    def close_lesson(self, day_id, session_id, outcome, progress, topic, sound_id, carried, now):
        d = next(x for x in self.sdays.values() if x["id"] == day_id)
        if d["closed"] is not None:
            return
        d["closed"], d["outcome"] = now, outcome
        if progress is not None:
            self.progs[session_id] = {"id": session_id, "session": session_id, "chat": d["chat"], "sound": sound_id, "completed": progress.completed_sections,
                                      "stopped": progress.stopped_at_section, "concept": progress.stopped_at_concept, "continuations": progress.continuations,
                                      "remaining": {**progress.remaining, "topic": topic} if progress.remaining else None, "status": progress.status, "continued_in": None}
        elif carried is not None and outcome in ("cancelled", "missed"):
            self.progs[carried].update(status="pending", continued_in=None)


class Studio:
    """A group, a bot with audio, the real job engine, the real session engine and the sound lesson flow."""
    def __init__(self, now=None):
        self.repo, self.gw, self.sink = SoundMem(), Gw6(), Alerts()
        self.now, self.day = now or utc("11:00"), DAY                                   # `day` is the lesson the helpers below drive
        self.cfg_cap(180)

    def cfg_cap(self, minutes):
        self.repo.cfg["sound_lesson_cap_minutes"] = minutes

    def handlers(self):
        mk = lambda: _cm(self.repo)  # noqa: E731
        return {**flow.make_handlers(mk, self.gw, lambda: self.now), **sf.make_handlers(mk, self.gw, lambda: self.now)}

    def tick(self, seconds=0, plan=True):
        self.now += timedelta(seconds=seconds)
        if plan:
            sf.plan(self.repo, self.now)
        run(sf.reconcile(self.repo, self.now))
        self.counts = run(jobs.run_due(self.repo.jobs, self.sink, self.now, handlers=self.handlers()))

    def at(self, local_clock, day=DAY):
        self.day = day
        self.now = utc(local_clock, day) - timedelta(seconds=1)
        self.tick(1)
        self.tick(0)

    def session(self, day=None):
        d = self.repo.sdays.get((G, day or self.day))
        return self.repo.sessions[d["session"]] if d and d["session"] else None

    def open_q(self):
        return next((q for q in self.repo.questions.values() if q["status"] == "open"), None)

    def vote(self, ok=5, bad=1):
        for i in range(ok):
            self.repo.answer(101 + i, True, self.now + timedelta(seconds=8))
        for i in range(bad):
            self.repo.answer(110 + i, False, self.now + timedelta(seconds=15))

    def finish_window(self):
        self.tick(int(self.session().settings["question_seconds"]) + R.CLOSE_GRACE_SECONDS + 1, plan=False)

    def teach_all(self, ok=5, bad=1, limit=80):
        for _ in range(limit):
            if self.session().status not in ("running", "scheduled"):
                return
            if self.open_q() is not None:
                self.vote(ok, bad)
            self.finish_window()


def _posted_studio(content=None):
    st = Studio()
    st.repo.add_sound(content, posted=DAY)
    return st


def test_a_full_sound_lesson_runs_with_audio_and_ends_with_the_assessment():
    st = _posted_studio()
    st.at("13:15")
    s = st.session()
    assert s is not None and s.kind == "sound" and s.settings["time_limit_minutes"] == 180 and s.title.startswith("Sound of the Day: Voiceless th")
    assert any("Sound of the Day: Voiceless th /θ/" in t and "never more than 3 hours" in t for t in st.gw.texts)                      # announced once, before the lesson
    st.teach_all()
    s = st.session()
    assert s.status == "done"
    assert [a for a, _ in st.gw.audios] == ["FILE-SOUND", "FILE-THINK", "FILE-THIN", "FILE-THUMB"]                                      # audio after the idea it belongs to
    assert any(q["text"] == "Which word contains /θ/?" for q in st.repo.questions.values())                                           # the assessment was asked
    st.tick(60)
    d = st.repo.sdays[(G, DAY)]
    assert d["outcome"] == "done" and d["closed"] is not None and st.repo.progs[s.id]["status"] == "finished" and st.repo.progs[s.id]["remaining"] is None
    assert not [t for t in st.gw.texts if "<script" in t]


def test_the_lesson_is_announced_once_and_the_audio_is_never_sent_twice():
    st = _posted_studio()
    st.at("13:15")
    for _ in range(4):
        st.tick(30)
    assert len([t for t in st.gw.texts if "Sound of the Day: Voiceless th" in t and "never more than" in t]) == 1
    st.teach_all()
    assert len(st.gw.audios) == len(set(st.gw.audios)) == 4


def test_audio_telegram_refuses_never_stops_the_lesson():
    st = _posted_studio()
    st.gw.audio_error = TelegramBadRequest("wrong file identifier")
    st.at("13:15")
    st.teach_all()
    assert st.session().status == "done" and st.gw.audios == []
    assert "session_audio_failed" in st.repo.open_alerts()


def test_a_lesson_cut_off_at_the_time_limit_saves_its_place_and_announces_it_will_continue():
    st = _posted_studio()
    st.cfg_cap(15)
    st.at("13:15")
    st.vote(1, 5)                                                                                                         # the first idea is not understood: it re-teaches
    st.tick(16 * 60, plan=False)
    st.tick(60, plan=False)
    s = st.session()
    assert s.status == "unfinished" and any("all the time we have" in t for t in st.gw.texts)
    p = st.repo.progs[s.id]
    assert p["status"] == "pending" and p["stopped"] == s.cursor["sec"] + 1 and p["completed"] == s.cursor["sec"] and p["remaining"]["sections"]
    assert st.repo.sdays[(G, DAY)]["outcome"] == "unfinished" and "sound_lesson_unfinished" in st.repo.open_alerts()


def test_the_next_lesson_carries_the_rest_first_and_never_repeats_a_completed_section():
    st = Studio()
    st.repo.add_sound(posted=DAY)
    st.cfg_cap(60)
    st.at("13:15")
    for _ in range(4):                                                                                                     # understand two ideas, then run out of time
        if st.open_q() is not None:
            st.vote(6, 0)
        st.finish_window()
    st.tick(61 * 60, plan=False)
    st.tick(60, plan=False)
    first = st.session()
    assert first.status == "unfinished"
    done_names = [c["name"] for sec in first.plan["sections"][:first.cursor["sec"]] for c in sec["concepts"]]
    assert done_names, "the test needs a section that was completed"
    prog = st.repo.progs[first.id]
    next_day = DAY + timedelta(days=1)
    st.repo.add_sound(with_audio(sound(name="Voiced th", ipa="/ð/", example_words_by_position={"initial": ["this", "that", "the"], "final": ["bathe"]},
                                       confusable_sounds=["/d/: the tongue stops the air"], common_errors=["Saying /d/ for /ð/."],
                                       exercises=[{**e, "questions": e["questions"]} for e in sound()["exercises"]], voicing="voiced"), words=("this", "that")), posted=next_day)
    st.gw.texts.clear()
    st.cfg_cap(180)
    st.at("13:15", next_day)
    second = st.session(next_day)
    assert second is not None and prog["status"] == "continued" and prog["continued_in"] == second.id
    assert "(carried over)" in second.title and "Voiced th" in second.title
    names = [c["name"] for sec in second.plan["sections"] for c in sec["concepts"]]
    taught_again = [c["name"] for sec in second.plan["sections"] if not sec["concepts"][0].get("quiz_only") for c in sec["concepts"]]
    assert not (set(done_names) & set(taught_again)), "a completed section must never be taught again (only the closing assessment asks about it)"
    assert names[0] == prog["remaining"]["sections"][0]["concepts"][0]["name"]                                             # the rest comes FIRST
    assert any("finish the lesson we did not complete" in t for t in st.gw.texts)
    st.teach_all()
    first_idea = first.plan["sections"][0]["concepts"][0]["explanation"].split("\n")[0]
    assert st.session(next_day).status == "done" and not any(first_idea in t for t in st.gw.texts)                          # what was finished is not taught again


def test_an_admin_can_continue_a_lesson_on_its_own_and_it_is_never_carried_twice():
    st = _posted_studio()
    st.cfg_cap(15)
    st.at("13:15")
    st.vote(1, 5)
    st.tick(16 * 60, plan=False)
    st.tick(60, plan=False)
    pid = st.session().id
    key = sf.start_now_job(st.repo.enqueue, G, DAY, st.now, "admin:1", progress_id=pid, carry_only=True)
    st.cfg_cap(180)
    st.tick(30, plan=False)
    st.tick(30, plan=False)
    cont = max(st.repo.sessions.values(), key=lambda x: x.id)
    assert cont.id != pid and st.repo.progs[pid]["status"] == "continued" and cont.title.endswith("(carried over)") and cont.settings["carry_progress_id"] == pid
    assert [c["name"] for sec in cont.plan["sections"] for c in sec["concepts"]][0] == st.repo.progs[pid]["remaining"]["sections"][0]["concepts"][0]["name"]
    again = sf.start_now_job(st.repo.enqueue, G, DAY, st.now + timedelta(seconds=5), "admin:1", progress_id=pid, carry_only=True)
    st.tick(10, plan=False)
    assert "sound_lesson_nothing_to_continue" in st.repo.open_alerts() and key != again


def test_a_lesson_that_keeps_running_out_of_time_stops_being_carried_by_itself():
    st = Studio()
    st.repo.cfg["sound.max_continuations"] = 1
    st.repo.add_sound(posted=DAY)
    st.cfg_cap(15)
    st.at("13:15")
    st.vote(1, 5)
    st.tick(16 * 60, plan=False)
    st.tick(60, plan=False)
    first = st.session()
    day2 = DAY + timedelta(days=1)
    st.repo.posts[day2] = 1
    st.at("13:15", day2)
    st.vote(1, 5)
    st.tick(16 * 60, plan=False)
    st.tick(60, plan=False)
    second = st.session(day2)
    assert second.status == "unfinished"
    assert st.repo.progs[first.id]["status"] == "continued" and st.repo.progs[second.id]["status"] == "dropped" and st.repo.progs[second.id]["remaining"]
    assert "sound_lesson_dropped" in st.repo.open_alerts()
    assert st.repo.pending_progress(G) is None


def test_a_lesson_cancelled_before_anything_was_taught_hands_the_carried_lesson_back():
    st = Studio()
    st.repo.progs[7] = {"id": 7, "session": 7, "chat": G, "sound": 1, "completed": 1, "stopped": 2, "concept": "x", "continuations": 0, "status": "pending", "continued_in": None,
                        "remaining": {**R.remaining_plan(K.assemble(sc.to_lesson(with_audio()), None), 1, 0), "topic": "Earlier"}}
    st.repo.add_sound(posted=DAY)
    st.at("13:15")
    s = st.session()
    assert st.repo.progs[7]["status"] == "continued"
    st.repo.sessions[s.id] = replace(s, status="cancelled", cursor={"phase": "start", "sec": 0, "con": 0, "att": 1})      # cancelled before the first message
    st.tick(60, plan=False)
    assert st.repo.progs[7]["status"] == "pending" and st.repo.sdays[(G, DAY)]["outcome"] == "cancelled"


def test_when_the_lesson_cannot_run_it_says_so_and_does_not_start_late():
    late = _posted_studio()
    late.now = utc("15:00")                                                             # the 60-minute catch-up window after 13:15 has gone
    late.repo.enqueue(sf.make_key(G, DAY, "sound.open"), sf.KIND_OPEN, {"date": DAY.isoformat()}, G, late.now)
    late.tick(1, plan=False)
    assert late.session() is None and "sound_lesson_missed" in late.repo.open_alerts() and late.repo.sdays[(G, DAY)]["outcome"] == "missed"
    none = Studio()
    none.now = utc("13:16")
    none.repo.cfg["sound.start_catchup_minutes"] = 0
    none.repo.enqueue(sf.make_key(G, DAY, "sound.open"), sf.KIND_OPEN, {"date": DAY.isoformat()}, G, none.now - timedelta(seconds=1))
    none.tick(1, plan=False)
    assert none.session() is None and none.repo.sdays[(G, DAY)]["outcome"] in ("missed", "skipped")
    nosound = Studio()
    nosound.now = utc("13:16")
    nosound.repo.enqueue(sf.make_key(G, DAY, "sound.open"), sf.KIND_OPEN, {"date": DAY.isoformat()}, G, nosound.now - timedelta(seconds=1))
    nosound.tick(1, plan=False)
    assert nosound.session() is None and "sound_lesson_no_sound" in nosound.repo.open_alerts() and nosound.repo.sdays[(G, DAY)]["outcome"] == "skipped"


def test_a_paused_lesson_does_not_run_but_a_manual_start_does():
    st = _posted_studio()
    st.repo.cfg["sound.paused"] = True
    st.at("13:15")
    assert st.session() is None
    sf.start_now_job(st.repo.enqueue, G, DAY, st.now, "admin:1")
    st.tick(1, plan=False)
    assert st.session() is not None and st.session().kind == "sound"


def test_a_lesson_waits_for_a_class_that_is_still_running_instead_of_overlapping_it():
    st = _posted_studio()
    from tests.test_cm3_pure import plan_with
    st.repo.create(plan_with(), kind="class")                                           # a class that has not finished (scheduled or running)
    st.at("13:15")
    assert st.session() is None and st.repo.sdays.get((G, DAY), {}).get("session") is None
    status, error = st.repo.step_job(G, DAY, "sound.open")
    assert status == "retry" and "still scheduled" in (error or "") or "cannot start yet" in (error or "")      # retried shortly, not dropped and not overlapped


def test_the_planner_queues_the_preflight_and_the_opening_and_follows_a_changed_time():
    st = _posted_studio()
    st.now = utc("09:00")
    out = sf.plan(st.repo, st.now)
    assert out["queued"] == 4 and st.repo.step_job(G, DAY, "sound.pre") and st.repo.step_job(G, DAY, "sound.open")
    st.repo.clock = "14:00"
    assert sf.plan(st.repo, st.now)["retimed"] >= 1
    assert st.repo.jobs.jobs[sf.make_key(G, DAY, "sound.open")].run_at == utc("14:15")
    st.repo.clock = None
    assert sf.plan(st.repo, st.now) == {"queued": 0, "retimed": 0}


def test_the_preflight_checks_the_group_the_sound_and_the_audio_and_raises_alerts():
    st = Studio()
    st.repo.add_sound(sound())                                                          # approved, not posted yet, no audio
    checks = run(sf.preflight(st.repo, st.gw, G, DAY, st.now))
    by = {c.id: c for c in checks}
    assert by["content"].status == "warn" and "No sound has been posted" in by["content"].detail and by["audio"].status == "warn"
    assert "sound_lesson_audio_missing" in st.repo.open_alerts() and st.repo.preflights[("sound_lesson", DAY)][0] in ("at_risk", "blocked", "ready")
    st.repo.sounds[1]["content"] = sound(production="")
    assert {c.id: c for c in run(sf.preflight(st.repo, st.gw, G, DAY, st.now))}["content"].status == "fail" and "sound_lesson_content_missing" in st.repo.open_alerts()


def test_health_for_sound_lessons():
    comp = health._sound_lessons({"sound_groups": 1})
    assert comp.status == health.GREEN
    assert health._sound_lessons({"sound_groups": 1, "sound_waiting": 2}).status == health.AMBER
    assert health._sound_lessons({"sound_groups": 1, "sound_dropped": 1}).status == health.AMBER and "Continue lesson" in health._sound_lessons({"sound_groups": 1, "sound_dropped": 1}).detail
    assert health._sound_lessons({"sound_groups": 1, "sound_missed_week": 1}).status == health.AMBER
    sound_row = [c for c in health._channel({"runway_sound": 0, "runway_word": 9, "runway_idiom": 9, "runway_warning_days": 3}) if c.name == "Sound of the Day content"]
    assert sound_row and sound_row[0].status == health.RED


def test_settings_and_roles():
    from app.cm import settings_layers as layers
    from app.cm.constants import DEFAULT_SETTINGS as D
    for k, v in (("sound.lesson_enabled", True), ("sound.paused", False), ("sound.lesson_delay_minutes", 15), ("sound.start_catchup_minutes", 60),
                 ("sound.auto_continue", True), ("sound.max_continuations", 2), ("sound.lock", False)):
        assert D[k] == v and k in layers.VALIDATORS, k
    assert layers.VALIDATORS["sound.lesson_delay_minutes"](20) == 20
    for bad in (9, -1, "x"):
        try:
            layers.VALIDATORS["sound.max_continuations"](bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} must be refused")
    assert D["sound_lesson_cap_minutes"] == 180
    assert roles.can(roles.OWNER, "sound.run") and roles.can(roles.MODERATOR, "sound.run") and not roles.can(roles.EDITOR, "sound.run")
    from app.cm import group_rules
    assert {"sound.paused", "sound.auto_continue", "sound.max_continuations"} <= {k for k, _ in group_rules.GROUP_SETTING_KEYS}


def test_the_engine_sends_audio_only_for_ideas_that_carry_it():
    plain = K.assemble(sc.to_lesson(sound()), None)                                     # no audio ids: concepts carry no audio
    assert not any(c.get("audio") for s in plain["sections"] for c in s["concepts"])
    st = _posted_studio(sound())
    st.at("13:15")
    st.teach_all()
    assert st.session().status == "done" and st.gw.audios == []


# ================================================================ the database side (read as text: no Postgres here)
def _read(rel):
    return (BACKEND / rel).read_text(encoding="utf-8")


def test_the_migration_matches_the_models_for_every_new_table_and_widens_two_constraints():
    mig, mod = _read("alembic/versions/0013_sound_of_the_day.py"), _read("app/database/models/cm_sound_models.py")
    assert 'down_revision = "0012"' in mig
    for table in ("cm_sounds", "cm_sound_progress", "cm_sound_days"):
        assert f"CREATE TABLE {table}" in mig and f'__tablename__ = "{table}"' in mod
        cols = re.search(rf"CREATE TABLE {table} \((.*?)\n    \)", mig, re.S).group(1)
        sql_cols = {m.group(1) for m in re.finditer(r"^\s{8}([a-z_]+) [A-Z]", cols, re.M)}
        body = re.search(rf'__tablename__ = "{table}"(.*?)(?=\nclass |\Z)', mod, re.S).group(1)
        model_cols = set(re.findall(r"^    ([a-z_]+): Mapped", body, re.M))
        assert sql_cols == model_cols, (table, sql_cols ^ model_cols)
    assert "'word','idiom','sound'" in mig and "'text','poll','audio'" in mig
    assert "'word','idiom','sound'" in _read("app/database/models/cm_channel_models.py") and "'text','poll','audio'" in _read("app/database/models/cm_session_models.py")
    assert "DELETE FROM cm_posts WHERE content_type = 'sound'" in mig                       # the downgrade can restore the old constraint


def test_every_document_column_of_the_sounds_table_is_present():
    mod = _read("app/database/models/cm_sound_models.py")
    for col in ("name", "ipa", "kind", "voicing", "production", "tongue", "lips", "teeth", "airflow", "example_words_by_position", "confusable_sounds", "differences",
                "common_errors", "exercises", "assessment_questions", "audio_file_ids", "status", "scheduled_for", "published_at"):
        assert re.search(rf"^    {col}: Mapped", mod, re.M), col
    for col in ("session_id", "completed_sections", "stopped_at_section"):
        assert re.search(rf"^    {col}: Mapped", mod, re.M), col


def test_the_sql_side_is_safe_by_construction():
    src = _read("app/cm/sound_store.py")
    assert "f\"SELECT" not in src and ".execute(f\"" not in src and "text(f" not in src
    for fn in ("start_lesson_now", "continue_lesson", "drop_progress", "set_lesson_paused"):
        body = re.search(rf"def {fn}\(.*?(?=\ndef |\Z)", src, re.S).group(0)
        assert '_need(role, "sound.run")' in body and "audit(" in body, fn
    assert "with_for_update" in re.search(r"def open_lesson.*?(?=\n    def )", src, re.S).group(0) or "_day_row" in src
    for secret in ("token", "password"):
        assert secret not in src.lower().replace("tokens", "")


def test_the_worker_runs_the_sound_planner_reconciler_and_handlers():
    t = _read("app/cm/tasks.py")
    assert "sound_store.plan_lessons()" in t and "sound_store.reconcile_sync()" in t and "sound_flow.make_handlers" in t
    assert 'kind.startswith(("class.", "exam.", "mock.", "lock.", "unlock.", "session.", "assign.", "sound."))' in _read("app/cm/jobs.py")


def test_the_dashboard_pages_exist_and_do_not_use_inline_styles():
    html = _read("app/admin_web/templates/cm_sounds.html")
    assert "style=" not in html and "onclick" not in html.lower() and "<script" not in html
    env = Environment(loader=DictLoader({"base.html": "{% block content %}{% endblock %}", "_cm_nav.html": "", "x": html}))
    out = env.get_template("x").render(role="owner", can_run=True, csrf="t", choices=[{"id": 1, "label": "Voiceless th /θ/", "status": "approved"}],
                                        groups=[{"chat": type("C", (), {"title": "Class", "chat_id": -1})(), "enabled": True, "paused": False, "post_time": "13:00", "delay": 15,
                                                 "waiting": [{"id": 3, "status": "pending", "topic": "Voiceless th", "completed": 1, "stopped_at": 2, "concept": "words", "left": 3, "continuations": 1}],
                                                 "lessons": [{"day": DAY, "sound": "Voiceless th /θ/", "title": "", "outcome": "done", "note": "", "stopped_at": None, "stopped_concept": "", "questions": 9,
                                                              "answers": 40, "accuracy": 82, "session_id": 5}]}])
    assert "Continue lesson" in out and "Start lesson now" in out and "82%" in out and 'name="csrf"' in out
    assert "Sounds" in _read("app/admin_web/templates/_cm_nav.html") and "cm_sound_router" in _read("app/admin_web/router.py")
    item = _read("app/admin_web/templates/cm_channel_item.html")
    assert 'name="exercises"' in item and 'name="assessment_questions"' in item and 'name="sound_kind"' in item and "style=" not in item
    router = _read("app/admin_web/cm_sound_router.py")
    assert router.count("csrf_protect") >= 4 and "sound.run" in router
