# Security notes (N1 + N2)

- Webhook: secret-token header verified in constant time, fail-closed when unset, before the body is parsed; one secret per bot.
- Replay/duplicates: update_id claimed with SET NX (two-phase), so Telegram retries never double-process.
- Consent/terms: removed by owner decision; no consent is recorded. Learners are created on first /start.
- Identity: numeric Telegram ID only; the username is a snapshot. Private chats only; bots and group chats are ignored.
- Output: every dynamic value is HTML-escaped; messages are split on escaped length (<= 4096); callback data <= 64 bytes, static codes only.
- Errors: every exception becomes a friendly message; real faults create incidents; blocked users are marked unreachable (no incident).
- Placement answers are validated server-side against the Redis session (stale/forged buttons are rejected); double taps are idempotent and locked.
- Data minimisation: no first name, phone number or message text is stored.

## N5
* Activation codes: OL + 8 chars, `secrets`, stored only as HMAC-SHA256 with a pepper, bound to one Telegram ID, one-time, expire in 48 h, shown once.
* Wrong-code attempts are counted per learner (settings-driven) and logged as outcomes only; the typed code is never stored or logged (and is redacted if it ever reaches a log).
* Admin website: scrypt passwords, signed HttpOnly + SameSite=Strict cookie, CSRF on every POST, account lock after 5 wrong passwords, strict CSP, `no-store`, `noindex`.

## N6 (admin bot)
* One bot, one token, one webhook route and secret (`/telegram/student/webhook`). Admin commands work in private chats only and only for an administrator: the owner is recognised by numeric Telegram ID, bound once from `OWNER_TELEGRAM_USERNAME` (see `docs/ONE_BOT_NOTES.md`); a username alone never grants anything after that.
* **Every** message and button press is authenticated. The Super Admin role is valid only for the Telegram ID in `SUPER_ADMIN_TELEGRAM_ID`
  (rotate the ID in `.env` and the old owner loses access at once; an unset ID fails closed).
* Strangers get **no reply at all** (not even an answered button). The attempt is logged once per 10 minutes plus every 50th attempt, without what they typed.
* A real admin without the needed permission gets one short refusal. Unknown commands/buttons need `admin.manage` (Super Admin only).
* Every sensitive action (verify, issue/reissue code, cancel request, suspend, reactivate, grant Pro, broadcast, cancel broadcast,
  maintenance, setting change, incident status) goes through a Confirm/Cancel card. The card's token is one-time, bound to that admin, expires in 5 minutes.
  The action re-checks its permission, then the service checks it again, then the audit entry is written.
* Activation codes: shown once to the issuing admin, committed to the database BEFORE they are shown, in a message that deletes itself
  (`admin_code_message_ttl_minutes`, default 15). Not stored, not logged. Caveat: Telegram keeps chat content on the admin's devices until the message is deleted.
* Critical-incident alerts carry only reference, severity, title, affected-learner count, service, time and status. Titles are scrubbed of paths, SQL, tracebacks and secrets.
* `/error` no longer shows tracebacks in Telegram unless `incident_telegram_show_traceback` is turned on.
* Broadcast text is escaped (never HTML-trusted); suspended and unreachable learners are skipped; delivery is throttled by the shared sender.
