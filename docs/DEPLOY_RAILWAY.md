# Deploying on Railway (alternative to the VPS in RUNBOOK.md)

Railway has no Docker Compose, so each compose service becomes a Railway service built from the same Dockerfile.
Check the current Railway UI: names of settings below may move. Railway gives you HTTPS and a domain, so you skip Caddy.

## Services
Create one project with: **PostgreSQL** (plugin), **Redis** (plugin), and three services from this GitHub repo, each with the Dockerfile path set to `backend/Dockerfile` (build from the repo root):

| Service | Start command | Notes |
|---|---|---|
| `api` | `uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips=*` | Generate a public domain. Health check path `/health`. Pre-deploy command: `alembic upgrade head` |
| `worker` | `celery -A app.tasks.celery_app.celery_app worker --loglevel=INFO --concurrency=2` | no public domain |
| `beat` | `celery -A app.tasks.celery_app.celery_app beat --loglevel=INFO` | **exactly one replica** (two beats would double-schedule) |

## Variables (same on all three; use Railway reference variables)
* `DATABASE_URL` and `DATABASE_URL_SYNC` both = `${{Postgres.DATABASE_URL}}` (the app now converts the plain `postgresql://` URL into the right driver form by itself). Do not add `?sslmode=...` to the async URL; asyncpg uses `ssl=`. Use the **private** network URL (no SSL needed).
* `REDIS_URL` = `${{Redis.REDIS_URL}}`
* Everything else from `.env` (see `.env.example`): `APP_ENV=production`, the bot token, `OWNER_TELEGRAM_USERNAME`, the webhook secret, `INTERNAL_SIGNING_SECRET`, `ACTIVATION_CODE_PEPPER`, `ADMIN_WEB_SESSION_SECRET`, `ADMIN_WEB_INITIAL_PASSWORD`, `SUPER_ADMIN_TELEGRAM_ID`, `GEMINI_*`, `PAYMENT_CONTACT_URL`, `SUPPORT_CONTACT`, `HEARTBEAT_PING_URL`.
* `PUBLIC_BASE_URL` = `https://<your-railway-domain>` (or your custom domain).

## After the first deploy
1. Register webhooks from a one-off shell on the `api` service: `PYTHONPATH=/srv python -m bots.set_webhook` (once: there is one bot).
2. Load and approve the seed words.
3. Backups: Railway's own database backups are a plan feature; **also** run your own `scripts/backup.sh` (needs `pg_dump` and `openssl`; run it from a laptop or a free CI job using the Postgres public URL), and run the restore drill.
4. Monitoring: UptimeRobot on `/health`; healthchecks.io URL in `HEARTBEAT_PING_URL`.
5. Limited database role: create `learnol_app` with `scripts/db_roles.sql` (connect with the public URL once) and give the runtime services its URL, keeping the owner URL only for the pre-deploy migration.

Cost note: three always-on services plus Postgres and Redis is the main monthly bill; check Railway's current pricing before you promise anything to learners.
