# Channel and group module, Phase 7 (Saturday mock test and three-weekly examination)

Every Saturday the group has a **mock test** (20 questions, timed) and every three weeks an **examination** (40 to 60 questions in sections, a stricter timer,
a pass mark). Each learner takes it **privately** with the bot, through a button the bot posts in the group; the group is **never locked**. Each learner gets a
private score and report; the group gets a summary and a leaderboard (a score beside a name, never a mistake beside one). An examination's results steer the topics
of the next cycle.

## Set up in this order
1. Deploy. `alembic upgrade head` (migration `0014`: six new tables, `cm_tests`, `cm_test_questions`, `cm_test_requests`, `cm_test_attempts`, `cm_test_answers`,
   `cm_test_messages`; nothing existing is renamed, widened or removed). **No webhook change is needed**, but the webhook must deliver `message` and `callback_query`
   (the preflight says so if it does not).
2. Open **Tests**. For each group set **Mock test time** (HH:MM, the open item the document left; with none set, **no mock test is held**) and, for examinations,
   **First examination** (YYYY-MM-DD, the other open item; with none set, **no examination is held**). The mock test day is `schedule.group.mock_test_weekday`
   (Saturday); examinations repeat every `schedule.group.exam_every_weeks` (3) weeks. Check the sizes, timers, pass marks and windows below.
3. Wait a day, or press **Schedule a test by hand** for a test in the next hours. Look at the test's page: its questions, its preflight, who tapped.
4. Rehearse in the **test** group (below).

## What happens for each test (default times; the mock test opens at its time T)
| When | What | Where it is decided |
|---|---|---|
| a week ahead | The planner creates the test row for each day the settings call for | `test_flow.plan` |
| T-25h | The questions are built from the lessons taught in the cycle | `test_flow.build_for`, `test_rules.build_test` |
| T-24h | Preflight (bot rights, webhook, questions ready, clashes); the **first announcement** | `test_flow.preflight`, `run_announce` |
| T-1h | The **second announcement** | `run_announce` |
| T | The test opens and the **button** is posted | `run_open` |
| T to T+24h | Learners start any time (the window; this is how a missed test is taken); each has their own timer | `test_flow.tap`, `answer` |
| each minute | Attempts past their timer are handed in; a test whose window ended is closed; a closed test is released | `test_flow.sweep` |
| release | The summary and leaderboard in the group; a private report for each attempt; weak ideas flagged | `release_test`, `run_result` |

## The numbers (all settings, all per group; the document's figures are the defaults)
| | Mock test | Examination |
|---|---|---|
| Questions | 20 (5 to 60) | 50 (40 to 60) |
| Timer for one attempt | 30 minutes (1.5 a question) | 60 minutes (1.2 a question: stricter) |
| Grace after the timer | 30 seconds | none |
| Pass mark | 60% | 60% |
| Window (starting any time) | 24 hours | 24 hours |
| Score shown at hand-in | yes (no answers) | no (held for the release) |
| Retake | no, unless an admin allows it | no, unless an admin allows it |

## Decisions I made (the document did not say)
1. **A test is not a session.** It is taken privately, so it has its own tables and the group is never locked. The Phase 3 engine is not involved. Phase 3's `mock` and
   `exam` session kinds stay unused.
2. **The window is the "missed test" rule.** A test opens at its time and learners may start until `window_closes_at` (24 hours by default). Each attempt has its own
   timer from the learner's Start. The group's results are made when the window closes, so a learner who took it late is included.
3. **Results are released when the window closes**, or when an admin presses **Release results** (needs the test closed and nobody still answering). `test.auto_release`
   switches the automatic release off. The mock test's score and breakdown (no answers) appear at hand-in; everything else, with an explanation of every answer, at the release.
4. **Where the questions come from.** Only lessons taught in the cycle (classes and sound lessons that finished as done or unfinished): their practice banks and their class
   questions, the same pool the take-away uses, so every question has a marking rule and an explanation. Nothing is written by a model on the day. A mock test covers the last
   `test.lookback_days` (7) days; an examination covers the last `exam_every_weeks` weeks.
5. **Weighted toward low mastery** with the take-away's rule: weight = 100 minus the class's per cent correct (50 if never measured), +25 if flagged for revision. An
   examination also counts the mock tests' results of the cycle. Every idea in the pool appears at least once if there is room.
6. **Mixed formats**: each format is spread evenly through the set.
7. **Sections of an examination are the weeks of the cycle** ("Week 1" to "Week 3"), an equal share each; a thin week gives what it can and the rest goes to the others.
   A hand-written set may name its own sections.
8. **"Ready, approved and not flagged"** means: a set the bot builds comes only from questions inside lessons an admin approved; a set an admin writes is approved by being
   saved; a test whose set is empty or below the minimum (10 for a mock test, 40 for an examination) stays **draft** with the reason, is never announced and, if it is still
   short at its time, is marked **missed** with a critical alert. A set between the minimum and the target opens with a warning.
9. **The preflight is 24 hours before** (the document's lead for tests); the set is built an hour before it. If the set is not ready, the announcements are not sent.
10. **An examination replaces that day's mock test** (`exam.replaces_mock`). The examination uses the mock test's time unless `schedule.group.exam_time` is set.
11. **The scheduling follows the settings** until the 24-hour announcement is due; after that only **Reschedule** (which tells the group) changes it. A test an admin made
    by hand never follows the settings. A cancelled test is not made again by the planner.
12. **Marking** is the take-away's: by the question's marking rule, an unanswered question counts as wrong, and at the release every answer is marked again.
13. **The best attempt counts** when an admin allows a retake. A retake is one more attempt, for one learner or for everyone, while the test is open.
14. **The leaderboard** shows the Telegram username when the learner has one (`test.leaderboard` = names), only the rank and score (ranks) or nothing (off). Ranking is
    score, then the quicker time; equal learners share a rank. Concept conclusions for the group need `min_responders` learners.
15. **An examination's weak ideas are flagged** in the class's concept statistics, so the lesson chooser puts them first, and are offered once to the next morning's review.
    The flag is cleared by the Phase 3 rule when the idea is later mastered.
16. **Pause** (`test.paused`) is an admin override, so the Moderator can use it. A paused group announces and opens nothing; an open test waits; **Start now** still works.
17. **Stop** hands in every attempt still running as it stands and closes the test; **Extend** adds hours and reopens a closed, unreleased test.
18. The tests count toward each learner's strengths and areas to improve, once per attempt.

## Questions for you
1. **The mock test time and the first examination date** are still open. Until they are set, nothing is held (the Overview says which groups have no mock time).
2. Is a **username on the leaderboard** acceptable, or should the default be ranks only? One setting changes it.
3. Should the **examination** show its score at hand-in like the mock test? It is held back for now.
4. Should an examination also be taken by **the channel's followers** who are not in the group? It is group-only now.

## What was not run
The SQL layer (`test_store.py`) and `tests/test_cm7_db.py` need PostgreSQL and SQLAlchemy and were not run in the build sandbox. The 45 tests in `tests/test_cm7_pure.py` run the whole
flow against an in-memory repository through the real job engine and pass; the Phase 0 to 6 suites still pass (280 tests).
