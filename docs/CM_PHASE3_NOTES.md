# Channel and group module, Phase 3 (teaching and assessment engine)

The engine every later phase uses to teach in a group: it teaches one idea, asks a poll, counts who understood, and re-teaches until
enough learners do. Phase 3 has no timetable of its own; a session is started from **Sessions** in the dashboard (a test session
with a pasted plan), and Phase 4 will start them from the daily schedule.

## Set up in this order
1. Deploy. `alembic upgrade head` (migration `0010`: seven new tables; nothing existing changes).
2. **Run `python -m bots.set_webhook` again** (from `backend/`, `PYTHONPATH=..:.`). Every learner's answer arrives as a `poll_answer`
   update, which the webhook did not request before. Until you do, the hourly group check raises the critical alert
   `webhook_missing_updates` (now worded for answers too), and a session would run with nobody counted.
3. The bot must be an admin of the group with the Phase 2 rights (the group shows **Passing**). A session does not start otherwise.
4. Open **Sessions**, choose the (test) group, keep or edit the sample plan, press **Start the session**. It starts within a minute.

## What was built (against the Phase 3 list)
| Requirement | Where |
|---|---|
| Eight question types, each with options, correct answer and marking rule | `session_rules.QUESTION_TYPES`, `validate_question`; `cm_questions.marking_rule` (`option_text`) |
| Non-anonymous quiz polls; every answer stored with all the document's fields | gateway `send_group_poll`; `bots/student_bot/poll_handlers.py`; `session_store.record_answer`; `cm_responses` |
| Understanding rate = correct / responders, always shown with the respondent count | `session_rules.fmt_rate`, `result_text`, `summary_text`; the dashboard `cm_pct` filter |
| Fewer than 5 responders: say so, show the count, no re-teach | `decide(...) -> small_sample` |
| At or above the threshold: next concept | `decide -> met` |
| Below: re-explain, new examples, likely confusions, a DIFFERENT question, re-evaluate; until met, 3 loops, or the time limit | `session_flow._result`, `_reteach`, `_ask`; plan `reteach[]` and `questions[]` |
| After 3 loops: flag the concept for revision | `cm_concept_stats.flagged`; alert `concept_flagged` (info); the Sessions page lists them |
| Group performance (percent correct and incorrect, participants, hardest questions, concepts needing work) | `session_rules.summarise`, posted at the end and shown on the session page |
| Individual performance (correct, incorrect, attempts, accuracy, strengths, areas to improve) | `cm_learner_stats`, updated when each question closes; shown to admins only |
| State saved after every phase; a restart resumes at the exact question | `cm_sessions.cursor` + `step_no`; `session_flow.watch` at every start |
| Dashboard: live view, threshold and loop settings, per-question and per-concept results | `/admin/cm/sessions/`, `admin_web/cm_sessions_router.py` |
| Audit log and health checks | `cm.session.*` and `cm.concept.flag` audit entries; **Sessions** tile on the Overview; alerts below |

## How a session runs
A plan is sections of concepts; a concept has an explanation, examples, confusions, optional `reteach` entries and a list of
`questions`. `questions[0]` is asked first; `questions[1]`, `[2]`, `[3]` are the different questions asked after each re-teach, and
`reteach[0]`, `[1]`, `[2]` are the re-explanations before them. The plan is checked before anything is sent (Telegram's limits:
question 300 characters, 2 to 10 options of 100, explanation 200).

One job (`session.step`) runs everything between two waits. The only waits are open polls. When a poll is sent, **the cursor, the
next step number and the next job are saved in one transaction**; the next job is due when the poll's window ends. A job for a step
that is no longer current does nothing, so a retry, a duplicate or a resume cannot run a step twice. The cursor is also saved after
every phase inside a step, so a crash half-way resumes at that phase.

Every message the session sends has its own row (`cm_session_messages`) and key, and goes pending, sending, sent, exactly as in
Phase 1. A message is never sent twice. One the bot lost track of is marked **unconfirmed**, not sent again, with a warning, and the
lesson continues. A **poll** in that state cannot be tied to its answers, so that question is **voided** (not counted) and the lesson moves on.

## Decisions I made (change any of them)
1. **Every question is a quiz poll the learner answers by choosing an option.** The group is locked during a class (Phase 4), so learners can only answer by poll and button. Sentence correction and sentence construction are therefore "choose the corrected sentence" and "choose the correctly built sentence". Free-text answers belong to the private assignments (Phase 5).
2. **A learner is the numeric Telegram ID in the `poll_answer`** (no foreign key to `users`: a group member may never have started the bot). Bots are ignored; an admin who votes counts as a learner. The username is a snapshot kept for admins only.
3. **Response seconds are measured to the moment our server receives the update**, because Telegram puts no time on a poll answer. A webhook delay makes an answer look slightly slower. `answered_at` is the same moment.
4. **How long a question stays open is a new setting, `question_seconds` (default 60, 15 to 600).** The document gives no number. The poll is also created with Telegram's own `open_period`, so Telegram stops taking answers by itself. The question is evaluated 5 seconds after the window; an answer that arrives later than that is turned away.
5. **A "skip" is someone who took part earlier in the session and did not answer this question.** They get a `skipped` row (no answer, not correct) and are **not** counted as responders, so they do not lower the rate or trigger a re-teach. Someone who never answered anything has no rows.
6. **Where the re-teach content comes from: the plan.** There is no AI generation in Phase 3. If a concept has fewer prepared questions than the loop limit needs, re-teaching ends early and the concept is flagged with the reason "no further question was prepared"; creating the session warns you about this in advance.
7. **Loops.** `max_reteach_loops` 3 means up to 4 questions per concept (the first ask and three after re-teaching). A flag **clears by itself** when a later session reaches the threshold on that concept.
8. **Time limit.** Taken from the chat's settings when the session is created (class 240 minutes, sound lesson 180), editable per session. It is checked before each teach and re-teach. Pause time counts toward it. When it is reached the session ends as **unfinished**: the cursor shows where it stopped, a closing message says nothing will be repeated, and `session_rules.remaining_plan` returns what is left for Phase 4's carry-over. Phase 3 does not resume an unfinished session.
9. **Settings are copied into the session when it is created** (threshold, fewest answers, loops, question seconds, time limit), so changing a default mid-lesson cannot change its rules. An admin can edit them for one session from its page; they apply from the next decision. The group's own defaults are on the Groups page (three keys were added there).
10. **One live session per group** (scheduled, running or paused). A second is refused.
11. **Pause** cancels the session's waiting jobs; nothing runs until **Resume**. A question open at the moment of the pause is closed when it is resumed, and **never earlier than its window** (a resume, retry or duplicate that arrives early queues itself for the end of the window). **Resume is refused while the group's gate is closed.**
12. **When the group's gate closes mid-session** (the bot was demoted, the group disconnected) the job engine cancels the waiting job, and the watchdog (every minute) **pauses the session with the reason** and raises an alert; it never leaves a session "running" with nothing to run. A session that never started is cancelled instead.
13. **Start check.** The first step looks at the bot's rights live (not the hourly result). If a right is missing the session is paused with a critical alert and says nothing in the group.
14. **Who may do what.** Start, pause, resume, cancel and per-session settings: `group.control` (Owner and Moderator). Everyone with the channel role can view.
15. **Only class and sound sessions run here.** Mock tests and examinations are taken privately (Phase 7); the tables allow them.
16. **What the group reads never contains a learner's name or who got an answer wrong.** Results are aggregates with their counts. Individual feedback to a learner is private and belongs to Phase 4. Messages use bold, italics and bullets and British spelling.
17. **Section mastery rate** is the mean of each concept's last understanding rate, over concepts with at least the minimum number of answers. A section with none shows "not enough answers".
18. **Strengths and areas to improve** use every session in the group. A concept counts only after two answers; strength is 80% or more, an area to improve is below the mastery threshold.
19. **Two columns are renamed** because the document's names are SQL keywords: `date` is `day`, `order` is `position`. `cm_session_messages` is an extra table (the message outbox). `cm_sessions` also holds `plan`, `cursor`, `step_no`, `resumes`, `settings`, `is_test`, `pause_reason`, `created_by`; `carryover_from` is there for Phase 4.
20. **A dead session step is critical** (kind `session.` joins `class.`, `exam.`, `mock.` in the critical list), and the session is paused by the watchdog.
21. **A test session posts to the real group.** Use a test group.

## Alerts you may see
`session_start_blocked` (critical), `session_paused` (warning, critical if the step died), `session_message_unconfirmed` (warning), `session_unfinished` (info), `concept_flagged` (info), `session_watch_failed` (warning), and `webhook_missing_updates` (critical, now also for answers).

## Still open from the document (do not guess)
- Real lesson plans: who writes them and in what form is Phase 4 (the plan here is JSON).
- The wording of the group messages is my draft (`session_rules.*_text`).
- Saturday mock-test time, date of the first examination, validation source (earlier phases).

## Known limits
- A quiz poll **shows the correct answer to a learner as soon as they vote**, and a vote cannot be changed. That is Telegram's quiz behaviour; the explanation you write appears with it.
- The worker runs once a minute, so each question takes its window plus up to a minute (about 65 to 125 seconds with the default 60).
- An answer that reaches the webhook after the window (for example because the server was down) is not counted, even though Telegram accepted it.
- A learner answering within milliseconds of the poll being sent could beat the bot writing down the poll's ID; that answer is ignored (nothing a person can do that quickly).
- Telegram quiz polls cannot be used in a channel with non-anonymous answers; this engine is for groups only.
- `question_parse_mode=None` and `explanation_parse_mode=None` are passed to aiogram 3.15's `send_poll` so the text is plain; this was not run against Telegram.

## Verified here / not verified
Verified: 36 new tests (stdlib only) that run the real flow and the real job engine against an in-memory repository and a fake Telegram: plan limits, marking, the decision table, a class that understands, three loops then a flag, recovery on the second try, a small sample, no names in the group, skips, a restart at the exact question, a step that dies half-way, a message lost in flight, a poll in doubt, stale and early duplicate jobs, the time limit, the watchdog, a blocked start, migration-vs-model for all seven tables; the Phase 0 to 2 tests and the other pure suites unchanged (one Phase 2 test list updated for `poll_answer`); Python syntax and undefined-name checks of every changed file; template parsing and no inline styles. One real bug was found and fixed by the tests: a resume or duplicate job could close a poll before its window ended.
**Not run:** `tests/test_cm3_db.py` and everything in `session_store.py` (no SQLAlchemy or Postgres in the sandbox), the migration on Postgres, the dashboard in a browser, aiogram calls against Telegram, `ruff`.
First real run: `alembic upgrade head`, `pytest -q -m db tests/test_cm3_db.py`, `python -m bots.set_webhook`, then start a test session in a **test** group with two accounts answering.
