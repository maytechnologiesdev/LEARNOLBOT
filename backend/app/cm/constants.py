"""Phase 0 constants taken from the build document (sections 0 and 1). Pure: standard library only.

Nothing here is a secret. The three IDs can be overridden from the environment (CM_CHANNEL_ID and so on), but the
defaults are the connected accounts in section 0 of the document, so a fresh install registers the right chats.
"""
from __future__ import annotations

# ---- Section 0: connected accounts
CHANNEL_ID = -1003851239703
CHANNEL_USERNAME = "MAYLEARNOLS"
GROUP_ID = -1003974566041
GROUP_USERNAME = "maylearnol"
TITLE = "MAY LEARNOL"
BOT_ID = 9248047509
BOT_USERNAME = "maylearnolbot"

CHAT_TYPES = ("channel", "group", "supergroup")
CHAT_STATUSES = ("active", "inactive", "removed", "disconnected")

# ---- Roles (section "Behaviour" of Phase 0)
OWNER, EDITOR, MODERATOR = "Owner", "Editor", "Moderator"
ROLES = (OWNER, EDITOR, MODERATOR)

# ---- Alerts
SEVERITIES = ("info", "warning", "critical")
ALERT_STATUSES = ("open", "acknowledged", "resolved")

# ---- Jobs
JOB_STATUSES = ("pending", "running", "retry", "done", "dead", "cancelled")
MAX_RETRIES = 3                      # "retries three times, then moves to dead_jobs" = 1 first run + 3 retries
RETRY_BACKOFF_SECONDS = (30, 120, 600)
JOB_LEASE_SECONDS = 300              # a job still 'running' after this long belonged to a process that died
MAX_DEFERRALS = 30                   # Phase 9: a job held back by the send pacer (Telegram said "slow down") this many times fails normally

# ---- Phase 9: pacing of every send (cm/pacing.py). Telegram's own limits are about 30 messages a second for the whole bot, about 1 a second to one chat
# and 20 a minute to one group or channel; the numbers below stay under them.
PACE_GLOBAL_PER_SECOND = 25
PACE_CHAT_PER_SECOND = 1
PACE_GROUP_PER_MINUTE = 18
PACE_MAX_INLINE_WAIT_SECONDS = 8.0   # a send that must wait longer than this is deferred (the job goes back in the queue) instead of blocking the worker

# ---- Settings layers
GLOBAL_SCOPE = "global"

# Section 1 "Default schedule" (local time of the chat) and "Fixed defaults". Every value is editable per chat.
# A time of "" would mean "off"; the defaults below are the ones the document states.
DEFAULT_SETTINGS: dict[str, object] = {
    "schedule.channel.word_of_day": "06:00",
    "schedule.channel.sound_of_day": "13:00",
    "schedule.channel.idiom_of_day": "20:00",
    "schedule.group.review": "05:00",
    "schedule.group.class_reminder": "06:45",
    "schedule.group.class_start": "07:00",
    "schedule.group.mock_test_weekday": "saturday",
    "schedule.group.mock_test_time": None,          # open item: Saturday mock test time (Phase 7). Empty = no mock test is held
    "schedule.group.exam_every_weeks": 3,
    "mastery_threshold": 60,                        # per cent
    "min_responders": 5,
    "max_reteach_loops": 3,
    "post_part_gap_seconds": 120,
    "repetition_days": 180,
    "preflight_lead_minutes": 60,
    "preflight_lead_minutes_tests": 24 * 60,
    "class_cap_minutes": 240,
    "sound_lesson_cap_minutes": 180,
    "retention_months": 12,
    "assignment_table": [                           # (lowest accuracy %, question count), highest band first
        {"min_pct": 80, "questions": 5}, {"min_pct": 60, "questions": 7}, {"min_pct": 50, "questions": 10},
        {"min_pct": 30, "questions": 12}, {"min_pct": 0, "questions": 15},
    ],
    "paused": False,                                # global or per-chat pause of every automatic activity
    # ---- Phase 1 (channel). Not in the document: added so every automated activity has a manual control.
    "channel.word_of_day.paused": False,            # pause one activity without pausing the rest
    "channel.idiom_of_day.paused": False,
    "channel.sound_of_day.paused": False,           # Phase 6: pauses the channel post of the Sound of the Day
    "channel.post_catchup_minutes": 180,            # a post that is late by more than this is skipped and alerted, not posted
    "channel.runway_warning_days": 3,               # Health Centre: warn when fewer days of approved content remain
    # ---- Phase 3 (teaching engine). Not in the document: how long a poll stays open. Every other number the engine uses is the
    # document's own (mastery_threshold, min_responders, max_reteach_loops, class_cap_minutes, sound_lesson_cap_minutes).
    "question_seconds": 60,
    # ---- Phase 4 (daily class). Not in the document: every automated activity needs a manual control, so each has a switch.
    "class.paused": False,                          # pause the daily class programme of one group (review, topic, reminder, class)
    "class.start_catchup_minutes": 60,              # a class that cannot start within this long of its time is marked missed, not started late
    "class.analysis_enabled": True,                 # mistake analysis of the group's messages
    "class.announce_mistakes": True,                # put anonymised common mistakes in the topic announcement
    "class.mistake_min_count": 2,                   # an example is shown only after it has been seen this many times (so nobody can be recognised)
    "class.feedback_daily_cap": 3,                  # private corrections one learner may receive per day (0 = none)
    "class.runway_warning_days": 3,                 # Health Centre: warn when fewer days of approved lessons remain
    # ---- Phase 5 (take-away assignments and the next-day review). Not in the document: every automated activity needs a manual control.
    "sound.lesson_enabled": True,                   # Phase 6: the interactive Sound of the Day lesson in the group (the channel post is separate)
    "sound.paused": False,                          # pause only the group lesson of this group
    "sound.lesson_delay_minutes": 15,               # the lesson opens this long after the channel post starts, so the post can be read and heard first
    "sound.start_catchup_minutes": 60,              # a lesson that cannot start within this long of its time is marked missed, not started late
    "sound.auto_continue": True,                    # finish a lesson that was cut off at the start of the next one
    "sound.max_continuations": 2,                   # how many times a cut-off lesson is carried over by itself before an admin decides
    "sound.lock": False,                            # close the group for messages during the lesson (needs the group's lock switched on)
    "assignment.paused": False,                     # no new take-away and no review for this group (an open assignment waits)
    "assignment.group_review": True,                # post the anonymised review in the group at the review time
    "assignment.private_results": True,             # send each learner their own result privately
    "assignment.review_questions": 3,               # most-missed questions explained in the group (0 = none)
    # ---- Phase 7 (Saturday mock tests and three-weekly examinations). Not in the document: every automated activity needs a manual control, and the document
    # leaves the sizes, timers and windows to the dashboard ("set in the dashboard", "adjustable", "configurable", "the window set by the admin").
    "schedule.group.exam_time": None,               # the examination's time; empty = the mock test's time. The first date is exam.first_date (an open item)
    "exam.first_date": None,                        # ISO date of the first examination (open item). Empty = no examination is held; then every exam_every_weeks weeks
    "test.paused": False,                           # pause every automatic step of the mock tests and examinations of one group (an open test waits)
    "test.auto_release": True,                      # release the results (private reports, group summary, leaderboard) when a test's window closes
    "test.lookback_days": 7,                        # a mock test covers the lessons taught in this many days before it
    "test.leaderboard": "names",                    # names | ranks | off: what the group's leaderboard shows (score only, never a mistake)
    "test.leaderboard_size": 10,
    "test.start_catchup_minutes": 60,               # the opening post is late by more than this: still posted while the window is open, with an alert
    "mock.enabled": True,
    "mock.question_count": 20,                      # the document: 20 questions, mixed formats
    "mock.duration_minutes": 30,                    # the timer of one attempt (1.5 minutes a question)
    "mock.pass_mark": 60,                           # per cent
    "mock.window_hours": 24,                        # a test missed at its time can be taken until this long after it opens
    "mock.instant_score": True,                     # the learner sees their score and breakdown (no answers) as soon as they hand in
    "mock.grace_seconds": 30,                       # an answer this long after the timer is still counted
    "exam.enabled": True,
    "exam.question_count": 50,                      # the document: 40 to 60 questions in sections, default 50
    "exam.duration_minutes": 60,                    # a stricter timer than the mock test (1.2 minutes a question)
    "exam.pass_mark": 60,
    "exam.window_hours": 24,
    "exam.instant_score": False,                    # an examination is released by the admin or at the window's close
    "exam.grace_seconds": 0,                        # no grace
    "exam.replaces_mock": True,                     # no mock test on the day of an examination
    # ---- Phase 8 (reports, leaderboards, analytics, retention). Not in the document: it gives no times, so these are the defaults I chose; every one is editable.
    "schedule.group.report_time": "18:00",           # the report of a week or month is made at this local time on the day after it ends (after the class and the Sound lesson)
    "report.enabled": True,
    "report.week.enabled": True,
    "report.month.enabled": True,
    "report.paused": False,                         # pause every automatic step of the reports of one group (a run waits; Build now still works)
    "report.private": True,                         # send each learner their own report privately
    "report.post_group": True,                      # post the review and leaderboard in the group
    "report.catchup_hours": 48,                     # a report built later than this after its time is not posted or sent by itself
    "report.history_periods": 6,                    # earlier periods shown in a learner's report
    "report.concepts_shown": 3,                     # ideas to revise (and, at most, questions) shown in the group post
    "leaderboard.display": "names",                 # names | ranks | off (a score beside a name, never a mistake)
    "leaderboard.basis": "correct",                 # correct (most correct answers) | accuracy (per cent, needs leaderboard.min_answers)
    "leaderboard.size": 10,
    "leaderboard.min_answers": 10,
    "retention.enabled": True,                      # global: the daily retention run (retention_months, above, says how long records are kept)
    # ---- Phase 2 (groups)
    "group.activate_any_adder": False,              # False: a group the bot is added to by someone who is not an admin is registered but switched off
}
