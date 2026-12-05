# Channel and group module, Phase 0 (foundations)

What this adds to the existing bot and dashboard. Nothing here posts to a channel or group yet; that starts in Phase 1.

## Where things are
| Piece | File |
|---|---|
| Pure logic (no database, tested without one) | `backend/app/cm/` : `constants`, `roles`, `settings_layers`, `updates`, `jobs`, `alerts`, `recovery`, `health` |
| SQL layer | `backend/app/cm/store.py` |
| Tables (9, all `cm_*`) | `backend/app/database/models/cm_models.py`, migration `0007_channel_management_foundations.py` |
| Duplicate-update gate in the webhook | `backend/app/cm/updates_gate.py`, used in `api/routes/telegram.py` |
| Job runner + cleanup (Celery and serverless) | `backend/app/cm/tasks.py`, schedules `cm_run_due_jobs` (every minute), `cm_purge_updates` (daily) |
| Startup recovery | `backend/app/cm/startup.py`, called from `app/main.py` after bootstrap |
| Dashboard | `/admin/cm/` (Overview with chats, Alerts, Audit log, Settings and Team), `admin_web/cm_router.py` |
| Tests | `tests/test_cm0_pure.py` (27, stdlib only), `tests/test_cm0_db.py` (needs Postgres) |

## Decisions I made (change any of them)
1. **Table prefix `cm_`** so nothing collides with the learner-bot tables. The document's `audit_log` is **not** a new table: channel actions go into the existing append-only `admin_audit_logs` with action names starting `cm.` (it already has actor, action, target, before, after, time and the no-edit/no-delete trigger). The Audit page filters on that prefix.
2. **Owner = the existing Super Admin** (`SUPER_ADMIN_TELEGRAM_ID`, or the super-admin web login). Editor and Moderator come from `cm_admins`, linked to a Telegram ID or a web username. The Owner adds them under Settings > Team.
3. **Columns added beyond the document**: `cm_updates_seen.bot` (the two bots have separate update numbering) and `completed_at` (so an update whose processing crashed is not lost); `cm_jobs.kind`, `payload`, `chat_id`, `locked_at`; `cm_settings.is_override`, `expires_at` (the third layer); `cm_alerts.occurrences`, `last_seen_at`, `last_notified_at` (grouping); `cm_admins.telegram_id`, `web_username`, `is_active`.
4. **"Retries three times"** = the first run plus three retries (4 runs), back-offs 30 s, 2 min, 10 min. Then a `cm_dead_jobs` row and a warning alert (critical for class, exam, mock-test, lock and unlock jobs).
5. **A permission backup is never overwritten.** Only one unrestored backup per chat is allowed (database-enforced). Saving a second one would record the already-locked state as the "original" and make a lock permanent.
6. **The duplicate check fails open.** The cache check still runs first; the database record is a second line of defence. If the database is down the update is processed rather than dropped.
7. **Who can read the audit log: Owner only.** The document does not say. Change `audit.read` in `roles.py`.
8. **No schedule runs for a chat with no timezone** (`schedules_active`). Setting it is on the Overview page.
9. The group is stored as type `supergroup` (Telegram's name for a `-100...` group).
10. Alerts: `info` stays on the dashboard; `warning` and `critical` also message the Owner through the existing admin-notification push, once per alert group, again if it escalates, and hourly while a critical one keeps failing.

## Known limits
- **A step interrupted between its side effect and being marked done runs again after a restart.** Finished steps never repeat, but a handler must be safe to re-run. Phase 1 handlers do this by recording the Telegram message ID before moving on.
- Step order inside a session is kept on recovery (the interrupted step goes first). Phase 3 must still enqueue step N+1 from step N so a step in back-off cannot be overtaken.
- `run_startup_recovery` restores permissions only for backups with no active session. Phase 3/4 register their session table with `recovery.register_session_provider`.
- Startup recovery uses the student bot's token. If the group's lock/unlock rights belong to another bot, change the gateway in `main.py`.

## Not verified here
This sandbox has no SQLAlchemy, FastAPI, Postgres or network. Verified: all 27 pure tests, the existing pure suites (unchanged results), Python syntax of every changed file, template/CSP/CSRF static checks. **Not run:** `tests/test_cm0_db.py`, the migration on a real database, the dashboard pages in a browser, `ruff`. Run `alembic upgrade head`, `pytest -q` and `ruff check . ../bots` in CI first.

## Still open from the document (do not guess)
Saturday mock-test time (stored as unset), per-chat timezone (unset until you set it), welcome-message and warning wording.
