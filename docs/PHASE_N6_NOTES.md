# Phase N6: minimal administration (Super Admin Telegram bot)

Built on `learnol_phase_N5`. Migration `0006_minimal_administration` (plain SQL). Checklist: `docs/N6_CHECKLIST.md`
(`python backend/tools/verify_n6_checklist.py`). Audit of N1-N5 done while building this phase: `docs/AUDIT_N1_N6.md`.

## What the owner can do from the admin bot now
| Command | What it does |
|---|---|
| `/admin` | Menu (only the buttons your role may use) and help |
| `/stats` | Learners, active (today / 7 days), Free vs Pro, suspended, unreachable, revenue (month / total), payments waiting, words published and pending, words delivered, quizzes and accuracy, open and critical incidents |
| `/users [id or @name]` | Find a learner; card with level, words, streak, plan, open request, lock; buttons **Suspend / Reactivate / Grant Pro** |
| `/pending` | Open payment requests with buttons: **Verify**, **Cancel**, **Issue / Reissue code** |
| `/verify ref bankref amount [date]` | Records the bank evidence (same rules as the website: amount >= price, unique bank reference, date sanity) after a Confirm card |
| `/subscriptions /codes /locked` | Lists (N5) |
| `/word` | Vocabulary menu; `/review /generate /inventory /publish /import` as before |
| `/broadcast` | Pick Everyone / Free / Pro / Level 1-5, send the text, see a preview with the recipient count, Confirm. `/broadcasts` shows results and lets you cancel |
| `/system` | Health (database, Redis, queue), maintenance switch, key settings. `/system keys` lists every setting, `/set key value` changes one (Confirm first) |
| `/logs [audit\|system\|jobs]` | Audit trail, persisted warnings/errors, failed background jobs |
| `/incidents [INC-ref]` | Open incidents worst-first with severity, count, affected learners and the first few IDs; mark investigating / resolved |
| `/errors`, `/error id` | Per-error audit from N4 (tracebacks now hidden by default) |
| `/cancel` | Abort the current step |

## Behaviour you should know
* **Strangers get silence.** Anyone who is not an active admin gets no reply (N5 answered "not authorised"). Logged once per 10 min per person.
* **Configured ID is the authority.** The Super Admin role works only for `SUPER_ADMIN_TELEGRAM_ID`. Change it in `.env` and the old owner is locked out immediately.
* **Confirm cards** for every sensitive action; the token is one-time, bound to you, valid 5 minutes. A double tap does nothing.
* **Activation codes** appear once, in a message that deletes itself after `admin_code_message_ttl_minutes` (15). The code is saved to the database *before* it is shown.
* **Critical alerts:** an incident becomes CRITICAL when 5 different learners hit it, or it recurs 20 times, inside 60 minutes (all three numbers are settings). A critical incident alerts you once per hour (setting) with a button that opens it. Resolving an incident re-arms its alert. Alerts reach Telegram within about a minute (the existing outbox sweep).
* **Broadcast** goes through the student bot, 25 learners per task, throttled; suspended and unreachable learners are skipped; a learner is never sent the same announcement twice except in one crash edge case (see below). You get a message when it finishes. A stuck broadcast is resumed automatically every 10 minutes.
* Announcement text is escaped, so `<b>` typed by an admin is shown literally. Limit 1500 characters (setting).

## Deviations from the written plan (please confirm)
1. **Stack traces are hidden in `/error`** by default (plan N6: "full technical details stay out of Telegram"). N4 showed them. Flip with `/set incident_telegram_show_traceback on`. Use the correlation ID with the server logs instead.
2. **Verify and issue are in the bot as well as the website** (the N6 exit criterion needs the bot). Both use the same services, so rules and audit entries are identical. Separation of duties still applies; the Super Admin is exempt.
3. **Role-based, not hard-coded to one person:** the N1 roles (finance verifier, code issuer, content manager) still work in the bot, with per-command permissions. Only the Super Admin row is tied to the configured ID. There is still no screen to create other admins.
4. **Incident severity** was never "critical" before. N6 adds escalation from impact (above). High-severity alerts (L6) are not sent.
5. `/logs system` needed a writer: `system_logs` was created in N1 but nothing wrote to it. A handler now stores WARNING+ lines (redacted). No retention yet.
6. **N5 deviation still open:** learners are not told that their Telegram ID and request details go to the payment administrator (plan N5.3), and there is no consent/terms screen since N2. NDPA 2023 expects a notice. Decide before N7 launch.

## NOT verified (be honest with yourself before relying on it)
The build sandbox cannot reach PyPI, so FastAPI, aiogram, SQLAlchemy, Celery and Redis could not be installed.
* **Run and passing here:** 33 new stdlib N6 tests + every earlier pure suite (9 + 29 + 34 + 30 + 10 + 10 + 52; the 30th N2 test needs real pytest for `parametrize`); all files byte-compile; N5 and N6 checklist scripts pass.
* **Run on real PostgreSQL 16 here:** the migration 0006 SQL (create, CHECK rejects a bad status, unique recipient blocks a duplicate, ON CONFLICT DO NOTHING, cascade delete, clean downgrade).
* **NOT run:** `tests/test_n6_db.py` (and the N2-N5 DB tests), the real Alembic chain 0001 -> 0006, every aiogram handler, the middleware, Celery tasks, the loop-aware KV/engine fix, the DB log handler, a real Telegram. Expect small framework-level fixes on first run, as in N2-N5. First run: `TEST_DATABASE_URL_SYNC=... pytest`, then click through every command once.

## Known limits
* Broadcast crash edge: a hard crash in the instant between Telegram accepting a message and the log row update can message one learner twice.
* Alerts and "broadcast finished" messages ride the one-minute outbox sweep (up to about a minute late).
* `/stats` "active" uses the learner's last learning activity date; "words delivered" counts first-time deliveries.
* Telegram keeps a copy of a code message until it deletes itself (and on any device that already synced it).
* No broadcast scheduling, no opt-out handling, no re-send to failed recipients (L7).
* The admin bot does not edit settings stored as structured JSON (levels, SRS parameters); use the website or a migration.
