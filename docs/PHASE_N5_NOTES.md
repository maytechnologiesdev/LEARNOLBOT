# Phase N5: subscriptions and payments (+ the dynamic admin website)

Built on `learnol_phase_N4_L4`. Migration: `0005_subscriptions_payments_admin_web`. Checklist: `docs/N5_CHECKLIST.md`
(generated and enforced by `python backend/tools/verify_n5_checklist.py`).

## What you can do now
**Learner:** `/upgrade` (or the *Go Pro* button) -> gets a reference like `ML-2026-000001`, the price (₦500 for 3 months), any
payment instructions you set, and the contact link `https://t.me/MAYTECHNOLOGIES`. After paying and being sent a code:
`/activate OLXXXXXXXX`. The reply shows the exact expiry in Lagos time. The message containing the code is deleted.

**Admin website (`https://<your-host>/admin`, username `MAYTECHNOLOGIES`):**
Overview (live counters) | Payments (verify with bank reference + amount + date, then issue the code; shown once) |
Codes | Subscriptions (search, grant/extend with a mandatory reason) | Locked (learners who hit the code limit, with Reset) |
Settings (**Pro price in naira**, code limit, lock length, code lifetime, payment instructions, separation-of-duties switch) |
Audit | Account (change password). A bell and toast alert appear without reloading; lists refresh themselves every 20 s.

**Admin Telegram bot:** receives "new upgrade request" and "code limit reached" alerts (the latter with a **Reset limit**
button); `/pending /subscriptions /codes /locked` list things. Verifying payments and issuing codes are on the website.

## First-time setup
1. `ADMIN_WEB_SESSION_SECRET` (random, 48+ chars) and `ADMIN_WEB_INITIAL_PASSWORD` (12+ chars) in `.env`; also set `ACTIVATION_CODE_PEPPER`
   and `INTERNAL_SIGNING_SECRET` (the app logs an error in production if any is unset or `change-me`).
2. `alembic upgrade head`, start the stack. The `MAYTECHNOLOGIES` account is created on first start. **Then delete
   `ADMIN_WEB_INITIAL_PASSWORD` from `.env`** and change the password on the Account page.
3. Route `/admin` through your HTTPS reverse proxy. The login cookie is `Secure` only when `APP_ENV=production`.
4. Optional: on Settings, put your bank account details in *Payment instructions* so learners see where to pay.

## Deviations from the written plan (please confirm)
1. **Learners are not told their Telegram ID and request details go to the payment administrator** (plan item N5.3), because you asked that
   learners are told nothing unnecessary. Note: consent/privacy screens were already removed in N2; NDPA 2023 expects a notice about
   what personal data is used. Revisit before launch (N0/N7).
2. **One generic failure message** for a wrong, used, expired, revoked or someone else's code. The learner is never told which.
3. **Verification and code issuing are on the website, not the Telegram admin bot.** The bot has read-only lists and the lock-reset button
   (N6 can add verify/issue in Telegram; the services are shared, so it is small work).
4. **Lock model:** 5 wrong codes in 60 minutes lock the learner for 60 minutes (both settings editable). While locked even the right code is
   refused. An admin reset (website or Telegram button) ends the lock at once and starts a fresh count. One alert per lock.
5. **Price changes apply to new requests only.** A request keeps the price it was created at; verification requires amount received >= that price.
6. Activation code lifetime is 48 hours (plan) and not 72 (the N3 default). Migration 0005 updates the stored value only if it was never edited.
7. `pro_telegram_ids` (the N4 stand-in) is removed. Pro now means an active, unexpired subscription, checked against the clock on every read.
8. Stacked months do not drift: the original day of month is remembered (31 Aug -> 30 Nov -> 28 Feb -> 31 May).
9. Reminders (7, 3, 1 days) go out once each, 09:00-20:00 Lagos only. A learner also gets one short message when Pro ends, and one when an admin grants Pro.

## NOT verified (be honest with yourself before relying on it)
The build sandbox has only the Python standard library and Jinja2. **Not run:** anything needing PostgreSQL, SQLAlchemy, FastAPI, aiogram,
Celery or Redis, including `tests/test_n5_db.py` and migration 0005 up/down. **Run and passing:** 52 N5 stdlib tests (month table, codes,
rules, attempt limiting, separation of duties, admin-site security primitives, every template rendered, learner-message minimality, redaction,
route CSRF/login coverage) plus all earlier pure tests. Expect small framework-level fixes on first run, as in N2-N4. Run:
`TEST_DATABASE_URL_SYNC=... pytest` and click through the website once (login, verify, issue, activate, lock, reset, price change).

## Known limits
* One web admin account (seeded). No UI to add more web admins, no MFA, no per-IP login throttle (the account locks after 5 wrong passwords for 15 minutes).
* The code is shown on one page load. If the admin closes it before copying, use **Reissue code** (this revokes the lost one).
* Telegram alert latency is up to about a minute (an outbox sweep runs every minute; the website shows the alert within 15 s).
* Admin alerts go to `SUPER_ADMIN_TELEGRAM_ID` only.
* Screenshots are not stored or accepted anywhere; evidence is the bank reference.
