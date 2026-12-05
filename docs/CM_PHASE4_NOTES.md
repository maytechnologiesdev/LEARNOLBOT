# Channel and group module, Phase 4 (daily class programme and classroom control)

The group's day, run by the bot: the morning review (a hook for Phase 5), the topic announcement, the reminder, the class itself with
a final assessment, the classroom lock, carry-over of unfinished work, mistake analysis with private feedback, and a preflight an hour
before each step. The class is one Phase 3 session, so the mastery rule, the re-teach loops, the four-hour cap and "what is finished is
never repeated" are the engine's.

## Set up in this order
1. Deploy. `alembic upgrade head` (migration `0011`: five new tables; nothing existing changes). **No webhook change is needed.**
2. Each group's timezone must be set, the bot must be an admin of the group with the Phase 2 rights, and the group must show **Passing**.
   For the lock the bot also needs **Restrict members**; with the lock switched on (the Groups page, "classroom lock") the preflight and the
   start of a class refuse to go on without it.
3. Open **Classroom**. Add at least three lessons: **Write a lesson** (a JSON object; a sample is filled in) or **Generate a draft** with the AI
   helper. Read each, then **Approve** it and say what you checked it against. Nothing is taught until a lesson is approved.
4. Check the times on the **Groups** page: review 05:00, reminder 06:45, class 07:00 (local time) are the document's defaults.
5. Do one full test in a **test** group: **Start class now**, answer with two accounts, and confirm the group closes when the class starts and opens when it ends.

## What was built (against the Phase 4 list)
| Requirement | Where |
|---|---|
| 05:00 review of yesterday's assignment, then the topic announcement | `class_flow.run_review` (calls `HOOKS.review`, Phase 5), then `run_topic` |
| Announcement: topic, short introduction, what learners should understand, objectives, estimated study time, class start | `class_rules.topic_text`; lesson fields in `cm_lesson_plans` |
| 06:45 reminder | `class_flow.run_reminder` |
| 07:00 class, up to four hours, carried-over time counts toward the cap | one Phase 3 session; `time_limit_minutes` = `class_cap_minutes` |
| Final assessment, then the take-away button (Phase 5) | the last section of the class plan; `class_flow.HOOKS.after_class` is where Phase 5 adds the button |
| Lock when the session starts, unlock when it closes; original permissions saved first | `classroom_lock.py`, `lock_store.py`, `session_flow._ensure_lock` / `_release` |
| Unlock on normal end, cancel, failure and startup recovery | `_release`; the minute-by-minute reconciler `class_flow.reconcile`; `recovery` (startup); **Unlock now** |
| Unfinished work carries over once; finished work is never repeated; a section unfinished twice goes to the take-away summary | `class_rules.split_unfinished`, `class_flow.close_class`, `cm_class_days.dropped` |
| Topic chosen from the review's weak concepts and earlier flagged concepts | `class_rules.choose_lesson` |
| Mistake analysis: seven categories, no learner names, anonymised examples, private feedback to learners who started the bot | `mistakes.py`, `class_store.handle_message`, `bots/student_bot/classroom.py`; `cm_mistake_log` has no learner column |
| Preflight 60 minutes before each activity | `class_flow.preflight`, `class_rules.evaluate_class`, recorded as activity `class` |
| Dashboard: edit or replace today's topic, start, pause, resume, cancel, change times, see the lock and Unlock now, mistake summary, carry-over status | **Classroom** page (`/admin/cm/classroom/`); pause, resume and cancel stay on **Sessions**; times on **Groups** |
| Audit log and health checks | `cm.class.*` and `cm.lock.*` audit entries; **Classroom lock**, **Lesson plans** and **Daily class** tiles on the Overview |

## How a day runs
```
planner (every minute) queues, for today and tomorrow:
   {chat}:{date}:class.pre1       topic time - 60 min   preflight
   {chat}:{date}:class.review     05:00                 review (Phase 5 hook) -> brings the topic forward
   {chat}:{date}:class.topic      05:02 (fallback)      choose the lesson, build the class plan, queue the class, announce it
   {chat}:{date}:class.reminder   06:45
   {chat}:{date}:class.pre2       class start - 60 min  preflight
class.topic queues the session's first step for 07:00. The Phase 3 engine does the rest.
reconciler (every minute): closes finished classes (carry-over, lesson status) and queues an unlock for every lock no live class holds.
```
A class that cannot start within `class.start_catchup_minutes` (60) of its time is **cancelled as missed**, not started late: a critical
alert says so and **Start class now** is the way to run it anyway.

## Decisions I made (change any of them)
1. **Lesson plans are written by an admin (JSON, validated) or drafted by the AI helper and then approved by an admin.** The document leaves this open. A draft the helper was unsure about is **flagged** and waits; an approval records what the admin checked it against (same rule as Phase 1). Editing an approved lesson turns it back into a draft. Nothing is taught from a draft or a flagged lesson.
2. **The AI helper is optional.** It is given only the topic you ask for, the names of concepts that need revising and the *number* of mistakes per category. No learner data, ID, username or message ever goes into a prompt.
3. **Which lesson is used today:** a lesson an admin chose for today (**Use today**), then one set for today's date, then the queue. In the queue, a lesson covering concepts flagged for revision (Phase 3) or reported weak by the review (Phase 5) wins; otherwise the oldest. A lesson dated in the future is not used early.
4. **The final assessment** is the lesson's own `assessment` questions (each names a concept it tests). With none written, one is made from the last question of every idea that has two or more questions. With neither, the class ends after the last section and the plan page warns you. Assessment questions are asked once, **without teaching the idea again**, and a weak result flags the concept for revision instead of re-teaching in the middle of an assessment.
5. **Carry-over is stored as a lesson plan row** (`carryover_flag`) made when an unfinished class is closed. It holds the unfinished concept and everything after it, each section marked `carried`. The next class puts it **first**, then today's lesson, then the assessment, as one session, so the four-hour cap covers both. The announcement says the carried-over topic is finished first.
6. **"Carried once":** a section already marked `carried` that is unfinished again is **dropped** (listed in `cm_class_days.dropped`, shown on the Classroom page, and passed to the take-away summary in Phase 5), never carried a second time. Sections of today's own lesson that were never reached carry for the first time.
7. **The unfinished concept restarts** (it is not resumed mid-question); completed concepts and sections are not repeated.
8. **Cancelled or missed class:** its lesson goes back to the queue as approved. A cancelled class does not carry anything over.
9. **The lock removes every way of sending** (messages, photos, polls, stickers, links previews...) and leaves everything else as it was (invite, pin, change info). It is the group's *default member permissions*; admins are not affected. The original permissions are saved in the existing permission backup **before** the lock and are never overwritten while open, so a second lock after a crash cannot save the locked state as the original. The lock record (`cm_lock_state`) and the backup open and close together, in one transaction.
10. **A paused class opens the group; resuming locks it again.** Otherwise a forgotten pause would leave the group locked. Pressing **Unlock now** on a running class pauses it first, so it does not lock the group again at its next step.
11. **A lock is released by whichever happens first:** the end of the class (inline), the minute reconciler (a lock whose session is paused, done, cancelled or missing and is more than two minutes old), the startup recovery, or **Unlock now**. A failed unlock never fails the class; it raises the critical alert `unlock_failed` and is retried every ten minutes.
12. **`unlock.session` jobs are exempt from the group gate**, so a group whose bot lost rights or was disconnected still gets its unlock attempted.
13. **Mistake analysis is rule-based, in the webhook call, on one message at a time.** About 40 pattern rules plus word lists (about 75 misspellings, American spellings and th-sounds), over seven categories. A rule fires only on a pattern that is wrong in almost every context, with guards ("does he go?" is correct). It reports a short fragment and its correction, not the sentence. No model is used, so it costs nothing and never invents a correction, but it only sees what a rule knows. The signature `mistakes.analyse(text)` is where a model could replace or add to it.
14. **What is stored:** `(day, category, anonymised example, count)`. No message, no sender, no column that could say who. The example is anonymised again before storage (mentions, links, e-mail addresses, long numbers, and any part of the sender's own name or username are removed).
15. **What the group and the dashboard may see:** category totals, and examples **seen at least `class.mistake_min_count` times (2)**. An example seen once is withheld, because in a small group a rare mistake can be recognised. The topic announcement includes up to three such examples (switch off with `class.announce_mistakes`).
16. **Private feedback** is one message per mistaken message to a learner who **has started the bot and is reachable**, capped at `class.feedback_daily_cap` (3) a day (0 turns it off). The cap is a counter per learner per day with no content, purged after two days. The message quotes their own words back to them, privately.
17. **Pronunciation** can only be seen in text (a spelling that follows a sound, such as "tink" for "think"). Audio is not analysed.
18. **Only a person's own words are analysed:** forwarded messages, messages via a bot, links, mentions, code, quoted lines, commands and messages under three words are skipped. Analysis runs only on messages Telegram delivers to the bot, from the time it joined; nothing earlier is read.
19. **Preflight** runs 60 minutes before the topic step and 60 minutes before the class. It checks: timezone and schedule, not paused, the bot's rights (including restricting members when the lock is on), the webhook (including `poll_answer`), message access, a lesson ready, no stale lock, and the lesson runway. A failed check raises its alert and the step re-checks live and **blocks** (no lesson: no class and a critical alert; missing right: the start refuses).
20. **Studying time** shown to learners is the lesson's own `estimated_minutes`, or worked out (two minutes to teach each idea plus the time a question stays open, a quarter more for re-teaching, rounded up to five minutes). Carried-over sections add their own estimate.
21. **New settings:** `class.paused`, `class.start_catchup_minutes` (60), `class.analysis_enabled`, `class.announce_mistakes`, `class.mistake_min_count` (2), `class.feedback_daily_cap` (3), `class.runway_warning_days` (3). All are per group on the **Groups** page.
22. **New capability `class.replace_topic`** (Owner, Editor, Moderator): choosing another lesson for today is an override, so a Moderator may do it. Writing, approving and generating lessons is `content.manage` (Owner, Editor); **Start class now** is `group.control` and **Unlock now** `recovery.run` (Owner, Moderator).
23. **Replacing today's topic** is allowed until the class starts. If the group has already been told a topic, the change is announced ("Change of plan") and the reminder is sent again after it.
24. **Two tables are added to the document's three:** `cm_class_days` (one row per group per local day) and `cm_feedback_counts`. Columns renamed because the document's names are SQL keywords: `date` is `day`. `cm_lock_state.original_permissions` is a copy for the page and the audit; **restoring reads the permission backup**.
25. **A test or manual session never locks the group** unless its settings say so; only a daily class sets `lock` (from the group's "classroom lock" switch).

## Alerts you may see
`class_no_content` (critical), `class_missed` (critical), `class_content_missing` (critical, preflight), `class_bot_cannot_run` (critical), `class_lock_stuck` (critical), `unlock_failed` (critical), `class_schedule_invalid` (critical), `class_webhook_errors` (warning), `class_runway_low` (warning), `class_no_messages` (warning), `class_closing_failed` (warning), `class_planner_failed` / `class_reconcile_failed` (warning), `class_<step>_failed` (critical: a step died after its retries). Each preflight alert resolves itself when its check passes.

## Still open from the document (do not guess)
- **The take-away button, the assignment and the morning review's content are Phase 5.** The hooks are `class_flow.HOOKS.review` and `HOOKS.after_class`; the dropped sections are stored for the summary.
- **Whether mistake analysis should use a model.** Rules were chosen for privacy, cost and predictability; say if you want a model added.
- The wording of the announcement, reminder and unlock messages is my draft (`class_rules.topic_text`, `reminder_text`, `unlocked_text`).
- Saturday mock-test time, date of the first examination, validation source (earlier phases).

## Known limits
- **The lock stops members writing, so mistakes are mostly analysed outside class.** That is how the document's two rules fit together.
- Telegram's permission model: the lock sets the group's default permissions. A member an admin gave *individual* permissions is not affected. Restoring puts back the exact object Telegram reported; a permission Telegram left out of its report is not restored by name.
- The worker runs once a minute: the topic appears up to a minute after 05:00, the reminder up to a minute late, an unlock after a cancel within about two minutes, and each question takes its window plus up to a minute.
- A rule-based analyser misses what no rule covers and cannot judge meaning or style. It will sometimes stay silent where a person would speak; it is built to stay silent rather than be wrong.
- American spellings (color, favorite, center) are corrected to British, which is the rest of the module's standard. Switch off analysis for the group if that is not wanted.
- The AI helper's lessons need an admin's reading. It is told to list what it is unsure of; it cannot know what it does not know.
- A class cancelled after it began is not carried over.

## Verified here / not verified
Verified: 46 new tests (stdlib only) that run the real daily flow, the real Phase 3 session engine and the real job engine against an in-memory repository and a fake Telegram: the seven mistake categories and "correct English is never corrected"; anonymising; the withheld-until-seen-twice rule; lesson validation; assembling carry-over, lesson and final assessment; which lesson is chosen; carry once and drop the second time; the lock's permissions; the planner's times and re-timing; the review hook steering the topic; the announcement once and never twice; no lesson means no class and a critical alert; pause; a missed class; the reminder; a whole class that locks, teaches, assesses and unlocks with the original permissions back; the assessment not re-teaching; a failed lock retried with the original kept; a crash after the lock; pause, resume and cancel with the reconciler; a failing unlock that never fails the class; an unfinished class carrying over and the next day finishing it first without repeating anything; the preflight; health tiles; migration vs models for all five tables; template rendering with sample data and no inline styles; the AI draft path. All earlier pure suites pass unchanged. Python syntax and undefined-name checks of every changed file.
Two real bugs were found by the tests and fixed: (1) the planner kept pushing the topic job back to its fallback time after the review had brought it forward; (2) `session_rules.remaining_plan` (Phase 3) dropped every extra key of the first remaining section, which would have lost the carried marker and let a section carry over twice. A third, smaller one: the announcement sender took its pause from a default bound at import, so it could not be skipped in tests.
**Not run:** `tests/test_cm4_db.py` and everything in `class_store.py`, `lock_store.py` and the SQL edits to `session_store.py`/`store.py` (no SQLAlchemy or Postgres in the sandbox), the migration on Postgres, the dashboard in a browser, the aiogram calls (`get_chat`, `set_chat_permissions` with the new payload, the group message hook) against Telegram, the AI helper against the real model, `ruff`.
First real run: `alembic upgrade head`, `pytest -q -m db tests/test_cm4_db.py`, then a full test class in a **test** group with two accounts (see the launch checklist).
