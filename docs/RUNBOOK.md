# MAY LEARNOL Runbook (N7)

Written for one operator working over SSH or from a phone. Server mode, `docker-compose.prod.yml`.
Commands run on the server in the repo root. `C="docker compose -f docker-compose.prod.yml --env-file .env"`.

## 0. First deployment (once)
1. Server: Ubuntu LTS, 2 GB RAM or more. Point the DNS A record of your domain at it. Put the domain in `.env` as `DOMAIN` and as `PUBLIC_BASE_URL=https://DOMAIN`.
2. Hardening: SSH keys only (`PasswordAuthentication no`), `ufw allow 22,80,443/tcp && ufw enable`, `apt install unattended-upgrades fail2ban`. Only Caddy publishes ports; Postgres and Redis are not reachable from outside.
3. `.env`: run `python3 backend/tools/generate_env_secrets.py` and paste the output. Fill the bot token (ONE bot), `OWNER_TELEGRAM_USERNAME`, `GEMINI_API_KEY`, `GEMINI_MODEL_ID` (the model ID you verified in N0), `SUPER_ADMIN_TELEGRAM_ID`, `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, and set `REDIS_URL=redis://:REDIS_PASSWORD@redis:6379/0`.
4. `$C up -d postgres`, then create the limited database role: `$C exec -T postgres psql -U learnol -d learnol -v app_password="'LONG-RANDOM'" -f - < scripts/db_roles.sql`.
   Put the **owner** URL in `MIGRATE_DATABASE_URL_SYNC` (`postgresql+psycopg://learnol:POSTGRES_PASSWORD@postgres:5432/learnol`) and the **limited** role in `DATABASE_URL` / `DATABASE_URL_SYNC` (`learnol_app`).
5. `./scripts/deploy.sh`. Then register the webhooks: `$C run --rm api sh -c "python -m bots.set_webhook"` (needs `PYTHONPATH`; if it complains, use `docker compose exec api env PYTHONPATH=/srv python -m bots.set_webhook`).
6. Load the seed words: `$C exec api env PYTHONPATH=/srv python -m app.vocabulary.seed.load_seed /srv/app/vocabulary/seed/starter_seed_v1.json` (they arrive as *pending*). Review them in the admin bot (`/word`), then approve and publish. Only after a person has read them may you use `--publish --confirm-reviewed`. The IPA and wording were written by the build, not an editor.
7. Set a free external monitor (UptimeRobot) on `https://DOMAIN/health`, and a dead-man's-switch (healthchecks.io) whose ping URL goes in `HEARTBEAT_PING_URL`. The worker pings it every 5 minutes; you are alerted when pings **stop** (worker or beat dead).
8. Cron on the host: `0 */6 * * * cd /srv/learnol && BACKUP_PASSPHRASE=... RCLONE_REMOTE=... ./scripts/backup.sh >> /var/log/learnol-backup.log 2>&1`. Install `rclone`, configure an off-server remote (Cloudflare R2, Backblaze B2, Google Drive). **Keep the passphrase somewhere that is not this server.**
9. Run the restore drill (section 4) and write the time into `docs/LAUNCH_CHECKLIST.md`.

## 1. Everyday
| Need | Command |
|---|---|
| Status | `$C ps` and `curl -fsS https://DOMAIN/health` |
| Logs (JSON, redacted) | `$C logs -f --tail=200 api` (also `worker`, `beat`, `caddy`) |
| Restart workers | `$C restart worker beat` |
| Update | `git pull && ./scripts/deploy.sh` |
| Roll back | `./scripts/deploy.sh rollback` (images only; see section 5 for the database) |
| What is wrong now | Owner commands in the bot: `/incidents`, `/logs`, `/system` |
| Who is the owner / lost account | `$C exec api env PYTHONPATH=/srv python -m bots.owner show` / `reset` (then the new account writes to the bot and is bound) |

Restarts are safe: Telegram retries any webhook that arrives while the API restarts (a few seconds), and `update_id` de-duplication stops double processing. Jobs are idempotent and acknowledged late, so a worker killed mid-task re-runs it.

## 2. Rotating secrets
| Secret | How | Side effect |
|---|---|---|
| Bot token | BotFather `/revoke`, put new token in `.env`, `$C up -d api worker`, re-run `set_webhook` | none |
| Webhook secrets | New value in `.env`, restart `api`, re-run `set_webhook` | none |
| `ADMIN_WEB_SESSION_SECRET`, `INTERNAL_SIGNING_SECRET` | New value, restart `api` | admin web users must log in again |
| Admin web password | `/admin/account` | none |
| `GEMINI_API_KEY` | New key, restart `api worker` | none |
| DB or Redis password | Change in Postgres/Redis **and** `.env`, restart everything | brief outage |
| `MASTER_ENCRYPTION_KEY` | Not used for stored data yet (L1). Do not change once keys are stored | |
| **`ACTIVATION_CODE_PEPPER`** | **Never rotate while codes are outstanding.** Every unused code stops working. If it leaks: revoke all unused codes in `/codes`, then rotate and re-issue | issued codes die |

If a secret was pasted in a chat, ticket or screenshot, treat it as leaked and rotate it before launch.

## 3. Dead-letter jobs
Failed jobs are kept in `dead_letter_jobs` (payloads are redacted, so they cannot be replayed verbatim). Most jobs here are driven by a schedule and are idempotent, so the safe "replay" is to re-run the schedule:
* Missed daily words: `$C exec api python -c "from app.core.queue import get_queue; get_queue().enqueue('learning.schedule_deliveries', {})"` (run with `PYTHONPATH=/srv`). Delivery is keyed by (user, date, slot): nobody gets the same words twice.
* Missed expiry notices / reminders: the next scheduled run picks them up.
* After fixing the cause, mark entries handled: `UPDATE dead_letter_jobs SET replayed_at = now() WHERE replayed_at IS NULL AND task_name = '...';`
(A guided replay screen is planned for L6.)

## 4. Backups and the restore drill
* Backup: `BACKUP_PASSPHRASE=... ./scripts/backup.sh` (encrypts with AES-256, verifies the file decrypts, optional off-server copy).
* **Drill** (do it before launch, then monthly): `BACKUP_PASSPHRASE=... ./scripts/restore_drill.sh`. It restores the newest backup into a throw-away database, checks core tables, prints the time taken, and drops it. Download a copy from the off-server location at least once and run the drill on that file, so you know the off-server copy is complete.
* Real restore (disaster): stop `api worker beat`, create an empty database, `openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:BACKUP_PASSPHRASE -in FILE | $C exec -T postgres pg_restore -U learnol -d learnol --clean --if-exists --no-owner`, `$C run --rm migrate`, start services. Updates sent while the system was down are redelivered by Telegram for up to about 24 hours.

## 5. Bad deployment
1. `./scripts/deploy.sh rollback` returns api/worker/beat to the previous images.
2. If the new release ran a migration that the old code cannot work with: restore the pre-deploy backup (deploy.sh makes one when `BACKUP_PASSPHRASE` is set) or run `$C run --rm migrate alembic downgrade -1`. Migrations are tested up and down, but downgrades can drop data, so prefer restoring the backup.

## 6. Outages
**Telegram down or slow:** nothing to do. Sends retry with back-off and honour `retry_after`; deliveries are only marked sent after Telegram confirms. After it recovers, check `/system` for pending items and let the next delivery cycle run.
**Gemini down or out of quota:** AI features (`/sentence`, `/explain`, generation) answer politely and offer a normal quiz, and an incident is recorded; objective quizzes, delivery and revision keep working. Check the quota/billing page of your Google project. If it is a bad key, rotate it (section 2). Admin generation jobs fail visibly and can be re-run.
**Postgres down:** `$C ps postgres`, `$C logs postgres`. Disk full is the usual cause (`df -h`, `docker system prune`, move old backups). The API returns the friendly maintenance message meanwhile.
**Redis down:** rate limits, confirmations and queues pause. `$C restart redis`; queued work resumes.
**Webhook stopped arriving:** `curl "https://api.telegram.org/bot<TOKEN>/getWebhookInfo"` and read `last_error_message`. Usual causes: expired certificate (check `$C logs caddy`), wrong secret, wrong domain. Re-run `set_webhook`.

## 7. Monitoring alerts you should have
UptimeRobot on `/health` (down), healthchecks.io on the heartbeat (worker/beat dead), host disk and memory alerts from your VPS provider, and the critical-incident alerts the bot sends the owner. The incident system itself is checked by the heartbeat: if workers stop, the pings stop and you are told.
