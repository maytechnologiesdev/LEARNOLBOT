# Channel and group module, Phase 8 (reports, leaderboards, analytics, retention)

Every week and every month the bot works out each learner's **report** from the real answers (class questions, take-away assignments, mock tests and examinations), sends it **privately**, and posts the group's **review and leaderboard**. The group's **analytics** (hardest questions, ideas needing revision, participation trends) hold counts only, never a learner. Every day **retention** removes learner records older than 12 months (adjustable), after summarising the periods it is about to lose. A learner can **delete their own data** (`/deletemydata`), an Owner can do it for them, and every run and request is logged.

## Set up in this order
1. Deploy. `alembic upgrade head` (migration `0015`: seven new tables; nothing existing is renamed, widened or removed). **No webhook change is needed.**
2. Open **Reports**. Each group has a **report time** (default 18:00 local; see decision 3). Set the leaderboard display (`names`, `ranks` or `off`) and basis (`correct` or `accuracy`).
3. Open **Data**. Check the retention period for each group (12 months) and that the daily run is on. The Overview tile says "has not run yet" until the first run (02:30 UTC) or **Run retention now**.
4. Wait for the first Monday evening, or press **Build now** for a complete past week (type its key, for example `2026-W47`). Look at the run's page.
5. Rehearse in the **test** group (below).

## What happens (defaults)
| When | What | Where it is decided |
|---|---|---|
| each minute | The planner makes one **run** for the latest complete week and the latest complete month of each group (once), and queues its jobs | `report_flow.plan` |
| report time - 60 min | Preflight: timezone, bot rights, data, clash with a lesson | `report_flow.preflight`, `report_rules.evaluate_report` |
| report time, the day after a period ends | **Build**: one report per learner who answered, the leaderboard, the analytics (stored in one transaction) | `report_flow.run_build`, `report_store.store_build` |
| then | **Post** the review and leaderboard in the group (outbox, never twice); **send** each learner their private report (claimed first, never twice) | `run_post`, `run_send` |
| any time | A learner sends `/report`: the last 30 days, worked out then, nothing stored | `report_flow.ondemand` |
| every day 02:30 UTC | **Retention** (see below) | `retention_flow.run_retention` |
| on request | **Deletion** of one learner's records | `retention_flow.request_deletion`, `run_delete` |

## What a report holds
Accuracy (with the counts behind it), the split by source, active days, **strengths and weaknesses** (the Phase 3 rule: an idea counts after two answers, strong at or above the mastery threshold), the **trend** against the period before (only when both periods have at least 5 answers), **history** (earlier periods of the same kind, from the stored reports), and the learner's place on the leaderboard. Only learners who answered in the period get one.

## The leaderboard
`correct` ranks by the number of correct answers; `accuracy` ranks by per cent among learners with at least `leaderboard.min_answers` (10) answers. Ties are broken by accuracy, then by answers; learners equal in all of them share a rank. The group sees a **score beside a name, never a mistake beside one**.

## The group analytics (no learner anywhere)
Participants, answers, accuracy, the split by source, every idea with its counts, **ideas to revise** (at least `min_responders` (5) different learners and below the mastery threshold, the Phase 3 small-sample rule), **hardest questions** (same condition), participation by day and **participation against the period before** (up, down, steady, first, or small when too few learners to call it).

## Retention and deletion
Retention runs per group with that group's `retention_months`. **Order matters**: (1) every complete week and month that starts before the cutoff is summarised into `cm_group_analytics` if it is not already; (2) learner records older than the cutoff are removed: class answers, take-away submissions and requests, test attempts and requests, learner statistics, reports, leaderboard rows, plus the activity log, finished jobs and resolved alerts; (3) the analytics of those periods are stamped "source purged". **Kept**: the analytics (counts only), the audit log, the deletion log. Counts already stored on a question, an assignment or a test (how many answered, how many were right) stay: they say nothing about who answered.
**Deletion on request** removes one learner's records in one transaction and marks the request done in the same one; the request row (learner's Telegram ID, time, counts) is the **deletion log**. **Replay** (Owner, Data page) carries every finished deletion out again after a backup is restored, but only on records that existed when each deletion was done.

## The 22 decisions
1. **The document names two tables, `reports` and `leaderboards`.** They are `cm_reports` and `cm_leaderboards` (the learner bot owns plain names). Five more hold what the flow needs: `cm_report_runs`, `cm_report_messages` (the outbox), `cm_group_analytics`, `cm_retention_runs`, `cm_deletion_requests`.
2. **Periods are a week (Monday to Sunday) and a calendar month.** A period is reported the day after it ends, so every report covers a complete period (the Saturday test and the Sunday release fall inside the week).
3. **Report time is not in the document; default 18:00 local.** It is after the daily class and the Sound lesson. The preflight warns if the time falls inside the daily class. Empty report time = no reports.
4. **Both the weekly and the monthly report are on by default**; each can be switched off, with `report.enabled` for both and `report.paused` for the pause.
5. **A report is made only for learners who answered in the period**; a quiet week sends nothing.
6. **Strengths, weaknesses and the trend use the Phase 3 rules** so the numbers agree with the rest of the module.
7. **Leaderboard basis defaults to `correct`** (the document does not say). `accuracy` needs a minimum number of answers so one lucky answer cannot win.
8. **`leaderboard.display` is separate from `test.leaderboard`** (default `names`, like Phase 7). `ranks` shows no names; `off` hides it.
9. **Private reports go only to learners who started the bot.** One who never did is "unreachable" (normal, not an alert); a timeout is "unconfirmed" and never sent again.
10. **A report that was sent is never overwritten by a rebuild**; the group review is posted once through the outbox. **Post again** and **Send now** are deliberate manual actions under new keys.
11. **A report built more than 48 hours after its time (`report.catchup_hours`) is kept but not posted or sent by itself**; an info alert says so and an admin presses Post or Send. Periods long past are not created by the planner at all (Build now makes any complete period).
12. **Pause waits.** A paused group builds nothing automatically; its run stays "planned" until resumed or built by hand (the Overview turns red two hours after the time).
13. **The analytics hold no learner.** There is no learner column and none inside the data. A concept or question is called out only with enough responders.
14. **`/report` shows the last 30 days and stores nothing.** It never outlives retention.
15. **Retention is 12 months per group (`retention_months`, already in the settings), run daily at 02:30 UTC** (before the 05:00 review). It is global-switchable with `retention.enabled`.
16. **Periods are summarised before their learner rows go.** A period that straddles the cutoff is summarised whole.
17. **Also purged by retention**: the activity log, finished and dead jobs, resolved alerts older than the cutoff. Not purged: the audit log (append-only by design), the deletion log, the analytics.
18. **Deletion removes the group-module records only.** The learner's account, level, words, quiz history and subscription belong to the learner bot and follow `docs/PRIVACY_PROCEDURES.md`. The Data page and the learner's confirmation say so.
19. **A learner confirms a deletion with a button, in the private chat only.** It cannot be undone; asking twice returns the same pending request; the learner is told once when it is done.
20. **The deletion log keeps the learner's Telegram ID** (and nothing else about them) so a restored backup can be cleaned again. It is not removed by retention.
21. **Messages already posted in a Telegram group cannot be removed by the bot.** A leaderboard that named a learner stays in the group until a group admin deletes it; the learner's confirmation says so.
22. **Exports are audited and role-gated.** The analytics CSV (no learner) needs `report.view` (Owner, Editor, Moderator); the learner reports and leaderboards CSV (IDs and usernames) needs `report.personal` (Owner, Moderator). Cells that a spreadsheet would run as a formula are written as plain text.

## Roles
`report.view` Owner, Editor, Moderator (analytics, export of the analytics) | `report.personal` Owner, Moderator (names, IDs, private reports, their export) | `report.manage` Owner, Editor (settings) | `report.run` Owner, Moderator (build, post, send, pause) | `data.manage` Owner (retention now, deletion, replay, retention months).

## Settings added (per group unless marked)
`schedule.group.report_time` 18:00 | `report.enabled` | `report.week.enabled` | `report.month.enabled` | `report.paused` | `report.private` | `report.post_group` | `report.catchup_hours` 48 | `report.history_periods` 6 | `report.concepts_shown` 3 | `leaderboard.display` names | `leaderboard.basis` correct | `leaderboard.size` 10 | `leaderboard.min_answers` 10 | `retention.enabled` (global) | `retention_months` 12 (existing).

## Open questions
1. Should the **weekly** report be sent on Monday evening, or on Sunday evening after the week's last test (then it would miss Sunday's own answers)?
2. Should a learner be able to **opt out of the leaderboard** (not built; `ranks` hides names for everyone)?
3. Should deletion also remove the learner from the **learner bot's** tables in one step (needs a decision on payment records first, see PRIVACY_PROCEDURES)?
4. Should retention also **anonymise the Telegram ID in the deletion log** after a longer period (it would then stop protecting against a restored backup older than that)?

## Not run in the build sandbox
`tests/test_cm8_db.py`, migration `0015`, the SQL in `report_store.py` (the tallies over responses, submissions and test answers especially), the dashboard routes and the bot handlers. The pure suite `tests/test_cm8_pure.py` (40 tests) runs the flows through the real job engine against an in-memory repository.

## Rehearsal in the test group
1. Answer a few class, take-away and test questions from two accounts, then **Build now** for the current week's key once the week is over (or temporarily set the system clock in a staging copy).
2. Check the run's page: the analytics, the leaderboard, the private reports and their status; the group post; the two accounts' private reports.
3. Press **Build now** again: nothing is posted or sent twice. Press **Post in the group again**: a second post appears.
4. Send `/report`; then `/deletemydata` from one account and confirm: the request appears in the deletion log, the rows go, the account is told once; the analytics stay.
5. **Run retention now** with `retention_months` set to 1 in the test group: old rows go, the periods appear as summarised with "source removed".
