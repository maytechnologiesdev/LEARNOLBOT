# Channel and group module, Phase 5 (take-away assignments and the next-day review)

The homework loop. When a class ends the bot posts a button in the group, "Get take-away assignment". A learner who taps it receives
the assignment privately, answers it in the bot, and the next morning at 05:00 the bot marks it, explains it in the group (no names),
sends each learner their own result and tells the topic selector which ideas still need work.

## Set up in this order
1. Deploy. `alembic upgrade head` (migration `0012`: five new tables and one new column, `cm_lesson_plans.practice`; nothing existing is
   renamed or removed). **No webhook change is needed** (the bot already receives messages and button presses).
2. Open **Classroom** and give each approved lesson a **practice** list (see below). Without it the assignment is built from the class's spare
   and repeated questions only, and the lesson page warns when the bank is smaller than the largest band of the size table.
3. Check the **size table** on **Assignments** (or the Groups page). The document's bands are the default: 80% and above 5 questions, 60 to 79%
   7, 50 to 59% 10, 30 to 49% 12, below 30% 15.
4. Do one full test in a **test** group: run a class, tap the button from two accounts (one that never used the bot), answer, press
   **Run the review now** on the Assignments page, and check the group review and the two private results.

## The lesson's practice bank (new, optional)
A lesson now has an optional `practice` list: questions for the take-away, each tied to a concept the lesson teaches. A question either has
**options** (the learner taps one) or none (the learner types). Every question has an **explanation** and a **marking rule**:

| Rule | A typed answer is right when |
|---|---|
| `option_text` (questions with options) | the option tapped is the correct one |
| `exact` | same words, capitals and punctuation (spacing is ignored) |
| `accepted` (the default for typed questions) | same words; capitals, spacing and the final full stop do not matter; any answer listed in `accepted` is also right |
| `keywords` | every required idea is present as a whole word or phrase (`{"all": [["vowel"], ["sound", "sounds"]], "none": ["spelling"]}`) and nothing forbidden is |

Optional on every question: `wrong_notes` (a wrong answer and why it is wrong) and `examples` (extra examples for the review). The AI helper
drafts a `practice` list with the rest of a lesson; it is approved with the lesson, so nothing reaches learners that an admin did not read.

## What was built (against the Phase 5 list)
| Requirement | Where |
|---|---|
| The five tables | `database/models/cm_assign_models.py`, migration `0012` (`cm_assignments`, `cm_assignment_questions`, `cm_assignment_requests`, `cm_submissions`, `cm_submission_answers`) |
| Button "Get take-away assignment" posted after the class | `assign_flow.after_class_hook` queues `{chat}:{date}:asg.create`; `run_create` builds the assignment and posts the button through the session outbox |
| The button is a link that opens the bot chat and passes the assignment ID | `https://t.me/<bot>?start=asg_<id>` (`assign_rules.start_link`); `bots/student_bot/assignment_handlers.py` |
| A learner who never opened the bot | Telegram shows its **Start** button once; pressing it sends `/start asg_<id>`; the learner is registered and the first question arrives (one press, not a second step) |
| Sent only to learners who tap | nothing is ever sent to a learner who did not; a tap is a row in `cm_assignment_requests` |
| Question count follows the table; admins can edit it | `assign_rules.size_for`, the `assignment_table` setting, the size table on **Assignments** |
| Questions target the concepts learners struggled with | `assign_rules.concept_weights`, `allocate`, `select_set` |
| Seven question kinds, each with a marking rule | `assign_rules.ASSIGN_TYPES`, `validate_question`, `mark` |
| Tracking | requests (who tapped, whether it reached them), submissions (answered, correct, incorrect, skipped, status), answers |
| 05:00 review | `assign_flow.review_hook` (called by Phase 4's `run_review`), `review_assignment` |
| Marks against the rules, finds misunderstood concepts, explains | `assign_rules.analyse`, `group_review_text`, `private_result_text` |
| Records the results in the learner database | `record_learner_stats` (the learner's totals, strengths and areas to improve) |
| A private result to each learner | one job per learner: `{chat}:{date}:asg{N}.res.{submission}` |
| Weak concepts to the topic selector | the hook's return value becomes `cm_class_days.weak_concepts`, which Phase 4's `choose_lesson` already uses |
| Assignments page | `admin_web/cm_assign_router.py`, `cm_assignments.html`, `cm_assignment.html` |

## Decisions
1. **One assignment per class session** (a unique key), made by a keyed job after the class closes as done or unfinished. A crash or a Telegram error is retried by the job engine; running it twice never makes a second assignment or a second button.
2. **No model writes the assignment.** It is chosen from questions an admin approved: the lesson's `practice` bank first, then class questions that were never asked (a concept the class understood never needed its spare questions), then class questions that were asked. The AI helper helps write the bank, but an unreviewed model answer never reaches a learner. If the pool is smaller than the table asks for, the assignment is shorter, the dashboard says how many are missing and an alert is raised; if it is empty, no button is posted (a draft with an alert).
3. **Size** comes from the class's per cent correct over every attempt. With no answers at all the mastery threshold stands in (the 7-question band) and the page says so.
4. **Targeting**: a concept's weight is 100 minus its first-attempt per cent correct (50 if not measured), plus 25 if it needed re-teaching, plus 25 if it is flagged for revision, plus a small floor so an all-understood class still gets a spread. Questions are shared out in proportion, never more than the pool holds, and a different kind of question is preferred each time. Only concepts the class reached are eligible: one that carries over to tomorrow is taught tomorrow.
5. **Sections dropped after two unfinished classes** weigh 100 and are summarised in the assignment (a short explanation and examples per concept, in the learner's introduction and named in the button post). They are never carried a second time (Phase 4).
6. **Question kinds**: multiple choice, grammar, sentence correction, vocabulary, fill in the gap, short answer, sentence construction (plus true or false and word identification from the class engine). Marking is always by rule. A typed answer is never "close enough"; if it should be accepted, it is listed in `accepted`.
7. **Only members receive it.** The bot asks Telegram whether the learner is in the group; a clear "no" is refused and nothing is stored; if Telegram cannot answer, the learner is let in rather than shut out.
8. **Delivery is private** and tracked: `delivered_at` is set only when the first question actually reached the learner. A tap that never arrived shows on the assignment page and as an amber **Take-away assignments** tile. There is no automatic re-send; the learner taps the button again and carries on where they were.
9. **Answers are marked at once and stored, but not shown as right or wrong.** The review the next morning explains them, so the explanation is not a copy of an instant answer key. A learner answers each question once, may skip, may stop and carry on later from the same link. An old button does nothing.
10. **The assignment stays open until the review.** A tap after the review is told it has closed. (The review closes it, and a learner's unfinished work is handed in as it stands.)
11. **The review is safe to repeat.** Closing, marking again (every answer is re-marked against the rule), analysing, adding to the learner's statistics (a stamp on the submission, so once), the group message (the outbox, so once) and the results (one keyed job each) all look at what already exists. Running it twice in the same morning returns the same weak concepts.
12. **Weak concepts follow the Phase 3 small-sample rule**: a concept is weak for the group only when at least `min_responders` (5) different learners answered on it and fewer than `mastery_threshold` (60%) of the answers were right. Below that the group review says it cannot draw a conclusion, and the learners still get their own corrections.
13. **The group review is aggregate only**: how many opened it, finished it, did part of it; the ideas to revise with every percentage and its count; the questions most people missed (setting `assignment.review_questions`, 3) with the correct answer, the most common wrong answer, why it is wrong and extra examples. No name, no ID, no one's mistake next to them.
14. **Private results are jobs**, one per learner, spaced by the job engine so a large group does not hit Telegram's limits. A learner who blocked the bot is marked `unreachable` (a normal state); a timeout is marked `unconfirmed` and **not** sent again; a rate limit goes back to waiting and retries. A learner who tapped but answered nothing gets no result.
15. **The learner's statistics** (`cm_learner_stats`) now count homework answers too, and strengths and areas to improve are recomputed from class and homework together. This changes one function of Phase 3 (`_learner_stats` now adds `assign_store.assignment_tallies`); nothing else of Phase 3 changed.
16. **Admin controls** (every automated step has one): **Create now** for a class with no assignment, **Choose the questions again**, **Write the questions by hand** (a JSON list, checked before saving), **Post the button again** (a second message, on purpose), **Run the review now**, **Cancel**, **Pause take-away assignments** and the size table. Questions are frozen once a learner has tapped (they are what the learner saw and what is marked).
17. **Two new capabilities**: `assignment.manage` (Owner, Editor: questions, regenerate, size table) and `assignment.run` (Owner, Moderator: create now, post again, run the review, cancel). Every operation checks the role and writes an audit entry.
18. **Four new settings** (per group, validated): `assignment.paused`, `assignment.group_review`, `assignment.private_results`, `assignment.review_questions`. A paused group makes no assignment and does no review; an open assignment waits and nothing is lost.
19. **Alerts**: `assignment_empty`, `assignment_short`, `assignment_review_failed`, `assignment_result_unconfirmed`, and a critical alert if an `assign.*` job dies. The **Take-away assignments** tile is red when an assignment was not reviewed after a day and a half, amber for a class with no assignment, an empty draft, a tap that never arrived or a result that may not have arrived.
20. **Hooks are registered by the worker only** (`assign_flow.register()` in `tasks.py`), never at import, and every hook does nothing for a repository that knows nothing of assignments. A test of the daily class stays a test of the daily class.
21. **What a learner typed is stored** (`cm_submission_answers.answer`) so the review can show it back. It is visible to admins only. Retention and deletion are decided with Phase 8 (privacy).
22. **Not run in the build sandbox**: the SQL layer (`assign_store.py`), the migration, the aiogram handlers and the dashboard routes (no SQLAlchemy, aiogram or FastAPI there). They are checked by reading, by a static check for undefined names, and by `tests/test_cm5_db.py` (run it in CI: `pytest -m db tests/test_cm5_db.py`). The flow, the rules, the texts and the wiring are tested without a database in `tests/test_cm5_pure.py` (42 tests).

## Open for the owner
- Should a learner who taps after the review still be able to do the assignment (marked at once, no group review)? Today they are told it has closed.
- Should the correct answer be shown at once after the last question, or only the next morning (today)?
- Do you want an AI-written top-up for a short pool, with an admin approving each question first? It would be an addition to **Assignments**, not a change to the flow.
- Should the old button be edited to "closed" after the review? Today it stays and opens the closed message.
