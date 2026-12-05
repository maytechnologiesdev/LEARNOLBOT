# Privacy procedures (N7, manual until L8)

Applies to data of learners under the Nigeria Data Protection Act 2023 (NDPA). Not legal advice: confirm timeframes and
duties with your lawyer. Contact for requests: the SUPPORT_CONTACT in `.env` (or the MAYTECHNOLOGIES admin account).
Decide and write down in `docs/decisions.md`: who handles requests, the response deadline (aim for 30 days or sooner), and the minimum learner age.

## 1. Receiving a request
1. Confirm the requester **is the account holder**: the request must come from the same Telegram account (message the admin account from the learner's own Telegram ID), or be confirmed by sending a one-time phrase to that account through the bot. Do not act on a request from anyone else.
2. Log it (date, Telegram ID, type, decision, date completed) in a private note. Keep the log without the learner's data.

## 2. Export ("what do you hold about me")
Run as the database owner (`$C exec -T postgres psql -U learnol -d learnol`). Replace `12345` with the learner's Telegram ID. Send the result to the learner privately, never in a group.
```sql
\copy (SELECT * FROM users WHERE telegram_id = 12345) TO 'users.csv' CSV HEADER
\copy (SELECT p.* FROM user_profiles p JOIN users u ON u.id = p.user_id WHERE u.telegram_id = 12345) TO 'profile.csv' CSV HEADER
\copy (SELECT s.* FROM user_settings s JOIN users u ON u.id = s.user_id WHERE u.telegram_id = 12345) TO 'settings.csv' CSV HEADER
\copy (SELECT h.* FROM level_history h JOIN users u ON u.id = h.user_id WHERE u.telegram_id = 12345) TO 'levels.csv' CSV HEADER
\copy (SELECT w.* FROM user_words w JOIN users u ON u.id = w.user_id WHERE u.telegram_id = 12345) TO 'words.csv' CSV HEADER
\copy (SELECT g.* FROM user_progress g JOIN users u ON u.id = g.user_id WHERE u.telegram_id = 12345) TO 'progress.csv' CSV HEADER
\copy (SELECT r.* FROM payment_requests r WHERE r.telegram_id = 12345) TO 'payment_requests.csv' CSV HEADER
\copy (SELECT s.* FROM subscriptions s JOIN users u ON u.id = s.user_id WHERE u.telegram_id = 12345) TO 'subscriptions.csv' CSV HEADER
```
Also export the quiz, sentence and delivery tables the same way (`quiz_attempts`, `sentence_attempts`, `delivery_log`; find the column with `\d table_name`). Leave out activation-code hashes and other people's data.

## 3. Correction
Level or settings: use the admin bot `/users`. Anything else: `UPDATE` inside a transaction after checking the row count.

## 4. Deletion
**Warning: every learner table uses `ON DELETE CASCADE` from `users`, including `payment_requests`, `activation_codes`, `subscriptions` and `subscription_events`.** Deleting the user row also deletes the payment history. If the law or your accountant requires you to keep payment records, archive them first:
```sql
BEGIN;
-- 1. archive what must be kept (minimal data; no username)
\copy (SELECT r.reference, r.amount_kobo, r.status, r.created_at, p.bank_reference, p.verified_at FROM payment_requests r LEFT JOIN payments p ON p.request_id = r.id WHERE r.telegram_id = 12345) TO 'retained_payments_12345.csv' CSV HEADER
-- (keep the file in the finance archive, not on a learner-facing system)
-- 2. remove the learner and everything cascading from it
DELETE FROM users WHERE telegram_id = 12345;
-- 3. rows that store the Telegram ID without a foreign key
DELETE FROM activation_attempts      WHERE telegram_id = 12345;
DELETE FROM activation_lockouts      WHERE telegram_id = 12345;
DELETE FROM notification_logs        WHERE telegram_id = 12345;
DELETE FROM incident_affected_users  WHERE telegram_id = 12345;
UPDATE incident_events SET telegram_id = NULL, user_message = '' WHERE telegram_id = 12345;
-- 4. audit log entries name the learner only by target text; keep them (append-only by design) but they hold no profile data
SELECT count(*) FROM users WHERE telegram_id = 12345;   -- must be 0
COMMIT;
```
Then tell the learner it is done. Old backups still contain the data until they expire (`KEEP_DAYS`, default 14): say so in your reply, and if you ever restore a backup, **re-run your deletion log** before the service reopens.

## 5. Retention (until L8 automates it)
Monthly: `DELETE FROM system_logs WHERE logged_at < now() - interval '90 days';` and `DELETE FROM incident_events WHERE occurred_at < now() - interval '180 days';`. Decide the periods in `docs/decisions.md`. Remove accounts inactive for more than your chosen period by the same deletion procedure.

## 6. Breach response checklist
Treat as a breach: leaked `.env`, database dump, bot token, backup passphrase, admin account taken over, server compromised, or data sent to the wrong person.
1. **Contain (first hour):** rotate the leaked secret (RUNBOOK section 2), revoke sessions (change `ADMIN_WEB_SESSION_SECRET`), suspend affected accounts, isolate the server if it is compromised. Keep logs; do not delete evidence.
2. **Assess:** what data, how many learners (affected-user lists: admin bot `/incidents`, database queries), since when, is it still happening, was it encrypted. Write times down.
3. **Notify:** under the NDPA a breach likely to harm people must be reported to the Nigeria Data Protection Commission within 72 hours of becoming aware, and affected people told promptly when the risk is high. Confirm the current rules and the reporting channel with your lawyer **now**, before you need them.
4. **Tell learners** (admin bot `/broadcast`, plain words): what happened, what data, what you did, what they should do (for Telegram-ID-only data usually: nothing, beware of fake "Pro" messages), whom to contact. No stack traces, no blame.
5. **Fix and record:** root cause, the fix, what changes (add to `docs/KNOWN_GAPS.md`), and a short written post-mortem.

## Group learning records (channel and group module)
Learners' records in the MAY LEARNOL groups (answers, take-away and test attempts, statistics, reports, leaderboard rows) are **kept for 12 months** (`retention_months`, adjustable per group) and then removed by the daily retention run, which is logged on the Data page and in the audit log. Totals that do not say who answered stay.

**A learner asks for deletion:** they send `/deletemydata` in the private chat and confirm; or the Owner enters the learner's Telegram ID on the **Data** page (type the ID twice). The request is queued, carried out in one transaction, logged in the deletion log, and the learner is told once. This does **not** touch the learner bot's own tables (account, level, words, quiz history, subscription): follow the procedure above for those, and decide first whether payment records must be archived. Messages already posted in a group (a leaderboard that named the learner) cannot be removed by the bot: ask a group admin to delete them.

**After restoring a backup:** press **Carry out every finished deletion again** on the Data page before the service reopens. It removes only records that existed when each deletion was done.
