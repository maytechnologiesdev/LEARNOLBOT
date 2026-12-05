# Channel and group module, Phase 9 (hardening and launch)

Tests: `tests/test_cm9_pure.py` (15, pacing and deferral), `tests/test_cm9_drills_pure.py` (5, the failure drills), `tests/test_cm9_health_pure.py` (21, Health Centre, audit, launch).
All 482 pure tests of the module pass. Migration `0016`. Nothing here was run against PostgreSQL, the real FastAPI app or aiogram (see "Not run" at the end).

## What was built

1. **Rate-limit handling** (`cm/pacing.py`, `cm/send_errors.py`). Every send goes through `PacedGateway` (wired in `gateway.open_gateway`, no flow changed). Spacing: 1 message a second to a chat, 18 a minute to a group or channel (Telegram allows 20), 25 a second for the whole bot (Telegram allows about 30). The counters live in Redis so the worker, a second worker and the API count the same sends. A wait of up to 8 seconds is taken in place; a longer one raises `SendDeferred` and the job engine puts the job back for that long WITHOUT using a retry (`cm_jobs.deferrals`, at most 30, then it fails the normal way). A 429 from Telegram stores a cool-down for that chat that every process obeys. If Redis is down the pacer keeps working on a private copy and the Health Centre says so (`pacing_degraded`). `classify` moved to `send_errors.py` and is still importable from `channel_flow`.
2. **Failure drills** (`tests/drills.py`, `tests/test_cm9_drills_pure.py`). The harness counts every call the bot makes to Telegram in one clean run, then runs the scenario again and kills the process before and after EACH call, restarts it the way production does (lease expires, `recover_stuck`, the minute ticks) and checks the result. Class day with its lock: 27 call points, 54 runs. The same, with the admin cancelling the class after the restart. Mock test through its release: every call point. Checks: the group is not left locked, no message or question is sent twice, the class ends `done` (or `cancelled`), no job is left dead or running, no message is left "sending", and a message that may have been lost has an alert.
3. **What the drills found, and the fixes.** (a) A message the dead process was sending when its session ended stayed `sending` for ever, with no alert: the reconciler now marks it `unconfirmed` and raises `session_message_unconfirmed` (`class_flow.reconcile`, `class_store.closed_sending_pieces`). (b) Learners answering a test while the server was down lost their time, because answers are judged when they are processed: the test sweep now leaves a heartbeat (`cm_beats`); if the gap is over 3 minutes, every open attempt and open window is moved later by the lost time (`cm/outage.py`), with a `test_timers_extended` warning. A silence over 6 hours is not given back by itself: a `server_outage_long` warning tells an admin to extend the test by hand. (c) Locking a group was not in the audit log, only unlocking: `cm.lock.lock` and `cm.lock.restore` are now written by the lock store, so every path that opens the group again is covered. (d) An admin pressing **Check now** was not audited: `cm.group.check_now`.
4. **Health Centre** (`cm/health_rules.py`, `health_sweep.py`, `health_store.py`, page `/admin/cm/launch/health`). Every failure type of the document's list has an alert type, a severity at each level and a sentence (`CATALOGUE`, 22 types, each tested). The sweep runs every 5 minutes inside the worker's minute run, raises what it sees (repeats are grouped) and resolves a catalogue alert whose problem has gone. New measurements: webhook state and backlog, Telegram error and 429 counts (the pacer's hourly counters), content-generation calls, errors, quota answers and slow calls (counters added to the AI gateway), database answer time, overdue jobs, disk, memory and load, and a drop in poll responses.
5. **Upcoming schedule** (`cm/activities.py`, `cm/schedule_view.py`). One list of every activity (13, all phases). The view shows the next 24 hours and 7 days, each item ready, at risk or blocked with its reason. It believes a stored preflight; before one exists it judges from the chat's state, the pause switches and the days of approved content left, so missing content shows as blocked days ahead. Tests fail if an activity has no preflight and is not covered by one, if a job kind the worker handles belongs to no activity, or if an activity is missing from the schedule.
6. **Audit**. Page: chat filter, CSV export (formula-safe), still append-only (database triggers from migration 0001). A test fails when a new admin function that takes `actor` and `role` writes no audit entry and is not on the checked list of functions that hand over to one that does.
7. **Recovery tools** (page `/admin/cm/launch/recovery`): re-run a dead job (uses the `cm_dead_jobs.rerun_at` column that had no code), and a global pause. Unlock now and resend a post already existed.
8. **Launch** (page `/admin/cm/launch/`, `cm/launch_rules.py`). The checklist: 8 items the system checks (an item cannot be signed while its check says no) and 3 a person confirms. The drill record. The pilot week: it passes only if it ends with no unresolved warning or critical alert (an `info` note does not count). Only the Owner signs.

## Decisions

1. The pacer defers rather than blocks a worker for more than 8 seconds, so one busy group never delays another.
2. A deferral is not a failure. The cap of 30 stops an endless loop.
3. A message the process died while sending is NEVER sent again (it may have arrived). It is marked unconfirmed and an admin is told. This matches the rule from Phase 3.
4. The downtime credit gives back the lost time up to 6 hours. A longer outage needs a human.
5. The health sweep owns only its own catalogue's alert types; it never closes an alert raised by a flow (a dead job, a removed bot).
6. The pilot week ignores `info` alerts.
7. Retention runs, reports and the take-away are listed as activities covered by the class or report preflight rather than given a preflight of their own.

## Questions for you

1. Should the pilot be allowed to start while a drill is still unrun? (Today it can.)
2. Is 6 hours the right limit for giving back test time?
3. Who must be told, in what order, when a critical alert is raised? Today it is only the Owner (the `contacts` item on the checklist asks you to write it down).

## Not run in the build sandbox

The SQL layer (`launch_store`, `health_store`, `test_store.beat` and `extend_open`, `class_store.closed_sending_pieces`, `lock_store` audit), migration `0016`, the routes, a real Redis and real Telegram. The drills run the real job engine, flows and pacer against in-memory repositories and a fake Telegram. A learner's tap or answer arriving while the server dies is not drilled by the harness (it arrives as a webhook update, which is held and redelivered by Telegram and claimed once by `cm_updates_seen`): run it by hand, see `FAILURE_DRILLS.md`.
