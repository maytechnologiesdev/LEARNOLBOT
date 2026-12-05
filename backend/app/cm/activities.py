"""Phase 9: every automated activity of the module, in ONE list. Pure.

The Health Centre's rule is that every phase's activities appear in the preflight and in the upcoming schedule. So both are built from this list, and a test
(tests/test_cm9_health_pure.py) fails when an activity here has neither its own preflight nor a `covered_by`, or when a phase's job kind is not listed.

  key         the name used in the schedule view
  scope       'channel' (the channel's own settings) or 'group' (each group's)
  phase       the build phase that made it
  time_key    the setting that holds its local time ('' = follows another activity, or is not a clock time)
  preflight   the `activity` value its preflight is recorded under in cm_preflight_results ('' = it has none of its own)
  covered_by  the activity whose preflight also checks this one (needed when `preflight` is empty)
  pause_keys  every setting that stops it (the first non-empty one is the reason shown)
  runway      the content runway key in the live counts ('' = needs no content stock)
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Activity:
    key: str
    label: str
    scope: str
    phase: int
    time_key: str = ""
    preflight: str = ""
    covered_by: str = ""
    pause_keys: tuple[str, ...] = ("paused",)
    runway: str = ""


ACTIVITIES: tuple[Activity, ...] = (
    Activity("word", "Word of the Day", "channel", 1, "schedule.channel.word_of_day", "word", "", ("paused", "channel.word_of_day.paused"), "runway_word"),
    Activity("idiom", "Idiom of the Day", "channel", 1, "schedule.channel.idiom_of_day", "idiom", "", ("paused", "channel.idiom_of_day.paused"), "runway_idiom"),
    Activity("sound", "Sound of the Day (channel post)", "channel", 6, "schedule.channel.sound_of_day", "sound", "", ("paused", "channel.sound_of_day.paused"), "runway_sound"),
    Activity("class_review", "Review of the previous take-away", "group", 5, "schedule.group.review", "", "class", ("paused", "class.paused", "assignment.paused"), "classes_runway"),
    Activity("class_topic", "Topic announcement", "group", 4, "", "", "class", ("paused", "class.paused"), "classes_runway"),
    Activity("class_reminder", "Class reminder", "group", 4, "schedule.group.class_reminder", "", "class", ("paused", "class.paused")),
    Activity("class", "Daily class", "group", 4, "schedule.group.class_start", "class", "", ("paused", "class.paused"), "classes_runway"),
    Activity("takeaway", "Take-away assignment button", "group", 5, "", "", "class", ("paused", "class.paused", "assignment.paused"), "classes_runway"),
    Activity("sound_lesson", "Sound of the Day lesson in the group", "group", 6, "", "sound_lesson", "", ("paused", "sound.paused", "channel.sound_of_day.paused")),
    Activity("mock", "Saturday mock test", "group", 7, "schedule.group.mock_test_time", "mock", "", ("paused", "test.paused")),
    Activity("exam", "Three-weekly examination", "group", 7, "schedule.group.exam_time", "exam", "", ("paused", "test.paused")),
    Activity("report", "Weekly and monthly reports", "group", 8, "schedule.group.report_time", "report", "", ("paused", "report.paused")),
    Activity("retention", "Daily retention run", "group", 8, "", "", "report", ("retention.enabled",)),
)
BY_KEY = {a.key: a for a in ACTIVITIES}

#: The job kinds the worker handles, by prefix, and the activity each belongs to. A test fails when a handled kind has no activity here.
JOB_PREFIXES: dict[str, str] = {
    "channel.": "word", "post.": "word", "group.": "class", "session.": "class", "class.": "class", "assign.": "takeaway", "sound.": "sound_lesson",
    "mock.": "mock", "exam.": "exam", "report.": "report", "retention.": "retention", "lock.": "class", "unlock.": "class", "deletion.": "retention",
}
