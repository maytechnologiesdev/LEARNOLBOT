# HTTP API

| Route | Auth | Notes |
|---|---|---|
| GET /health, GET /health/deep | none | deep checks db, redis, queue |
| POST /telegram/student/webhook | `X-Telegram-Bot-Api-Secret-Token` must equal TELEGRAM_STUDENT_WEBHOOK_SECRET | 403 on mismatch or unset secret (checked before reading the body); 400 malformed; `{"status":"duplicate"}` for a repeated update_id; 500 (and the claim is released so Telegram retries) if processing raised |
| POST /internal/jobs/{name}, /internal/cron/{name} | HMAC-signed (N1) | used fully in L9 |

Student bot commands: /start /level /settings /help. Callback data scheme: see `bots/student_bot/callbacks.py`.
