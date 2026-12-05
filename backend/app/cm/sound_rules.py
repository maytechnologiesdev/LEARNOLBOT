"""Phase 6 rules: the group half of Sound of the Day. Pure: standard library only.

The channel half (the staged post with audio) is Phase 1's pipeline with a third kind, "sound". This module decides the rest:

  - WHEN the interactive lesson runs in the group (after the channel post has had time to go out)             sound_instants
  - how a lesson is put together: a lesson that was cut off comes first, then today's sound, then the assessment   (class_rules.assemble)
  - what a lesson leaves behind when it stops: where it stopped, what is left, what is never repeated            progress_after
  - what the group is told                                                                                         announce_text
  - the preflight list for the lesson                                                                              evaluate_sound
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.cm import class_rules as K
from app.cm import session_rules as R
from app.cm.channel_rules import Check, plan_status, post_instant
from app.cm.session_rules import esc

OUTCOMES = ("", "done", "unfinished", "cancelled", "missed", "skipped")
PROGRESS_STATUSES = ("pending", "continued", "finished", "dropped", "cancelled")
MANUAL_CONTINUE_STATUSES = ("pending", "dropped", "cancelled")          # an admin may continue a lesson in any of these states
SOUND_TIME_KEY = "schedule.channel.sound_of_day"                        # the same time as the channel post: one setting, one clock for both halves
MISSED_MARK = K.MISSED_MARK


# ------------------------------------------------------------------ the day's times
def sound_instants(day: date, tz: str, cfg: dict, clock: str | None) -> dict[str, datetime | None]:
    """post: when the channel post starts. start: when the group lesson is opened, `sound.lesson_delay_minutes` later, so the learners have
    the channel post to read and the audio to hear first. pre: the preflight, `preflight_lead_minutes` before the start."""
    if not clock or not cfg.get("sound.lesson_enabled", True):             # `clock` is the CHANNEL's Sound of the Day time: one clock for both halves
        return {"post": None, "start": None, "pre": None}
    post = post_instant(day, clock, tz)
    start = post + timedelta(minutes=int(cfg.get("sound.lesson_delay_minutes", 15)))
    return {"post": post, "start": start, "pre": start - timedelta(minutes=int(cfg["preflight_lead_minutes"]))}


# ------------------------------------------------------------------ what a lesson leaves behind
@dataclass(frozen=True)
class Progress:
    status: str                       # finished | pending | dropped | cancelled
    completed_sections: int
    stopped_at_section: int | None    # 1-based; None when the lesson finished
    stopped_at_concept: str
    remaining: dict | None            # {title, sections}: the idea in progress and everything after it. Completed work is never in it.
    continuations: int                # how many times this lesson's leftovers have already been carried by a session


def progress_after(session_status: str, plan: dict, cursor: dict, *, carried_continuations: int | None, max_continuations: int) -> Progress | None:
    """sound_progress for a session that has ended. `carried_continuations` is None when the session carried nothing, else the number
    of earlier carries of the lesson it carried. Returns None when there is nothing to record (a lesson cancelled or missed before it began)."""
    n = len(plan["sections"])
    if session_status == "done":
        return Progress("finished", n, None, "", None, 0 if carried_continuations is None else carried_continuations)
    if session_status not in ("unfinished", "cancelled"):
        return None
    sec, con = int(cursor.get("sec", 0)), int(cursor.get("con", 0))
    if cursor.get("phase") == "start":
        return None                                                                      # nothing was taught: nothing to continue
    rem = R.remaining_plan(plan, sec, con)
    if rem is None:                                                                      # the cursor was at the very end: that is a finished lesson
        return Progress("finished", n, None, "", None, 0 if carried_continuations is None else carried_continuations)
    concept = plan["sections"][sec]["concepts"][con]["name"] if sec < n and con < len(plan["sections"][sec]["concepts"]) else ""
    cont = 0 if carried_continuations is None else carried_continuations + 1
    if session_status == "cancelled":
        status = "cancelled"
    elif carried_continuations is None:
        status = "pending"                                                               # the first leftover of a lesson is always carried
    else:
        status = "pending" if cont < max_continuations else "dropped"                    # after max_continuations carries an admin decides
    return Progress(status, sec, sec + 1, concept, rem, cont)


def carry_of(progress_topic: str, remaining: dict) -> dict:
    """The `carry` argument of class_rules.assemble: the sections still to teach, each marked carried."""
    return {"topic": progress_topic, "sections": [dict(s, carried=True) for s in remaining["sections"]]}


# ------------------------------------------------------------------ what the group reads
def announce_text(*, sound_label: str | None, carry_topic: str | None, minutes: int, start_clock: str | None, cap_minutes: int, locked: bool) -> str:
    out = []
    if sound_label:
        out.append(f"<b>\U0001F50A Sound of the Day: {esc(sound_label)}</b>")
        out.append("This is the interactive lesson that goes with today's post in the channel. We will see how the sound is made, hear it in words, "
                   "practise it and finish with a short assessment.")
    else:
        out.append("<b>\U0001F50A Sound of the Day: finishing our last lesson</b>")
    if carry_topic:
        out.append(f"<b>First</b> we finish the lesson we did not complete last time ({esc(carry_topic)}), from the place where we stopped. "
                   "Nothing we finished will be repeated." + (f" <b>Then</b> today's sound." if sound_label else ""))
    out.append(f"It will take about <b>{esc(K.fmt_minutes(minutes))}</b> and never more than {esc(K.fmt_minutes(cap_minutes))}."
               + (f" We begin now ({esc(start_clock)})." if start_clock else ""))
    out.append("Please answer each question in the poll that follows. Use headphones if you can: there is audio." + (" The group is closed for messages until the lesson ends." if locked else ""))
    return "\n\n".join(out)


# ------------------------------------------------------------------ the preflight
@dataclass(frozen=True)
class SoundFacts:
    timezone_valid: bool
    enabled: bool
    paused: bool
    bot: str = "ok"                   # ok | <a group_rules state> | unknown
    bot_detail: str = ""
    webhook: str = "n/a"              # ok | errors | missing_updates | n/a | unknown
    webhook_detail: str = ""
    sound: str = "none"               # ready | none | invalid | unposted
    sound_label: str = ""
    sound_detail: str = ""
    audio: str = "n/a"                # present | missing | n/a
    busy: str = ""                    # the title of another live session in the group, or ""
    carry_label: str = ""             # a lesson waiting to be continued
    unfinished_dropped: int = 0       # lessons whose automatic continuations are used up


ALERTS = {
    "schedule": ("sound_lesson_schedule_invalid", "critical"),
    "bot": ("sound_lesson_bot_cannot_run", "critical"),
    "webhook": ("sound_lesson_webhook_errors", "warning"),
    "content": ("sound_lesson_content_missing", "critical"),
    "audio": ("sound_lesson_audio_missing", "warning"),
    "busy": ("sound_lesson_group_busy", "warning"),
}


def evaluate_sound(f: SoundFacts) -> list[Check]:
    out: list[Check] = []

    def add(id_: str, status: str, detail: str, name: str) -> None:
        out.append(Check(id_, status, detail, name))

    if not f.timezone_valid:
        add("schedule", "fail", "The group has no valid timezone, so the lesson cannot be timed.", "Timezone and schedule")
    elif not f.enabled:
        add("schedule", "skip", "The Sound of the Day lesson is switched off for this group.", "Timezone and schedule")
    else:
        add("schedule", "pass", "Timezone and lesson time are valid.", "Timezone and schedule")
    if not f.enabled or not f.timezone_valid:
        return out
    add("paused", "fail" if f.paused else "pass", "The lesson is paused, so nothing will run until it is resumed." if f.paused else "The lesson is on.", "Not paused")
    if f.bot == "ok":
        add("bot", "pass", "The bot is an admin of the group with the rights it needs.", "Bot ready in the group")
    elif f.bot == "unknown":
        add("bot", "warn", f"Telegram could not be asked about the bot's rights. {f.bot_detail}".strip(), "Bot ready in the group")
    else:
        add("bot", "fail", f"The bot cannot run a lesson in the group. {f.bot_detail}".strip(), "Bot ready in the group")
    if f.webhook == "missing_updates":
        add("webhook", "fail", f.webhook_detail or "The webhook does not deliver poll answers, so no answer could be counted.", "Bot receiving answers")
    elif f.webhook == "errors":
        add("webhook", "warn", f"Telegram reports problems delivering updates. {f.webhook_detail}".strip(), "Bot receiving answers")
    elif f.webhook == "unknown":
        add("webhook", "warn", "The webhook state could not be read.", "Bot receiving answers")
    else:
        add("webhook", "pass", "Poll answers reach the bot.", "Bot receiving answers")
    content = {"ready": ("pass", f"Ready: {f.sound_label}." + (f" {f.carry_label} will be finished first." if f.carry_label else "")),
               "unposted": ("warn", f"No sound has been posted in the channel yet; today's lesson will use {f.sound_label or 'the next approved sound'} once it is." if f.sound_label
                            else "No sound has been posted in the channel yet."),
               "invalid": ("fail", f"{f.sound_label} cannot be taught yet. {f.sound_detail}".strip()),
               "none": ("fail", "There is no approved sound for this day, so there is nothing to teach." + (f" {f.carry_label} can still be continued." if f.carry_label else ""))}
    st, detail = content.get(f.sound, content["none"])
    if f.sound == "none" and f.carry_label:
        st = "warn"
    add("content", st, detail, "Sound ready and approved")
    if f.audio == "missing":
        add("audio", "warn", "The sound has no audio, so the lesson will go out without it.", "Audio ready")
    elif f.audio == "present":
        add("audio", "pass", "Audio is attached.", "Audio ready")
    if f.busy:
        add("busy", "warn", f"Another session ('{f.busy}') is still live in the group. The lesson waits for it and is marked missed if it overruns the catch-up window.", "Group free")
    else:
        add("busy", "pass", "No other session is live in the group.", "Group free")
    return out


def alert_for(check: Check) -> tuple[str, str] | None:
    if check.status in ("pass", "skip") or check.id not in ALERTS:
        return None
    t, on_fail = ALERTS[check.id]
    return t, on_fail if check.status == "fail" else "warning"


def alert_types() -> list[str]:
    return [v[0] for v in ALERTS.values()]
