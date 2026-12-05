# Channel and group module: Admin Audit & Health Centre (built on Phase 9)

Phase 9 built most of this section. This pass compared it against the document line by line, fixed what was wrong and filled what was missing.

## Found and fixed
| Found | Fix |
|---|---|
| A failed preflight showed in the schedule with **no reason** (the reader looked for a key, `ok`, the stored checks do not have) | `centre_rules.preflight_reason` reads `status` / `detail` / `label`; a failure is named before a warning |
| The Health page computed the live indicators but **showed none**; the webhook, Telegram, content-provider and server figures lived only in the worker | The five-minute sweep saves its measurement to `cm_health_snapshots` (migration 0017); the page shows it, and treats anything older than 20 minutes as stale ("not measured yet" is grey, never green) |
| No single red/amber/green view of **the bot, channel, group, schedule, content, jobs, integrations** | `centre_rules.areas` (Health page "Overview" and the Overview page "Summary"); the worst finding, component, open alert or schedule item in each area decides its colour |
| "Groups locked and for how long, with an Unlock now button" was missing from the Health page | Locked-groups table on the Health page and the Recovery page; red when no class holds the lock or it passed the class limit |
| The class preflight never checked that the group's **original permissions can be saved before a lock** | New check `backup` (alert `class_lock_backup`: critical if Telegram will not show the permissions, warning if Telegram could not be asked). No lock planned: no check |
| "Repetition conflicts" was in the document and the alert text but never measured | `channel_store.channel_counts` counts approved or scheduled items the repetition period keeps out of the runway |
| Audit filters: no date range | `date_from` / `date_to` (UTC, both days included) on the page and the CSV export; they replace "days back"; a bad date is ignored |
| Recovery tools: no **restart a session** | `session_store.restart_session` (role `recovery.run`, audit `cm.session.restart`): cancels the waiting jobs, raises `resumes` (new job key), queues the step again from the saved cursor. Paused sessions are resumed, finished ones refused. Messages are tracked pieces, so nothing already sent is sent twice |
| Owner alerts reached Telegram as a bare line | `cm_alert` notifications now carry an icon and a link to `/admin/cm/alerts` |

## Not changed, and why
- **Message access.** The preflight reports "the bot cannot read group messages" (the privacy-mode flag). It does not prove that recent messages arrived, because nothing stores when the last group message came in and a quiet group is not a fault. Needs a decision before it is built.
- Resending a post stays on the Channel posts page, beside the message; the Recovery page links to it.

## Tests
`tests/test_cm10_centre_pure.py` (13): the reason reader, the seven areas, indicator rows, locked-group rows, the audit window, the backup check, **the Done-when case (bot demoted, content missing, job failing: each warns before its scheduled time and all show in the overview)**, and wiring checks for the restart tool, the snapshot, the migration and the pages. `test_cm9_health_pure.py`: the migration test no longer pins 0016 as the newest; the audit-coverage list names `launch_store.restart_session`, which hands over to the audited `session_store.restart_session`.

## Not verified here
SQLAlchemy and FastAPI are not installed in this sandbox, so the SQL (snapshot save/load, open locks, live sessions, repetition count), migration 0017 and the routes were byte-compiled and read, not run. The four changed templates were rendered with sample data. Run the database tests and `alembic upgrade head` before relying on them.
