# MAY LEARNOL decisions (N0)

Fill the **Your answer** column and the date. N0's exit criterion is: no open items. "Build default" is what the code does today.

| # | Decision | Build default | Your answer | Date |
|---|---|---|---|---|
| 1 | Super Admin (numeric Telegram ID) | `SUPER_ADMIN_TELEGRAM_ID` | **8312485876** (admin username and web login: MAYTECHNOLOGIES) | 2026-11-03 |
| 2 | Who verifies payments in v1 | the Super Admin, from the admin bot or `/admin` | | |
| 3 | Free content cap | Level 4 (`free_content_cap_level`) | | |
| 4 | Activation codes | `OL` + 8 characters, 48 hours, one use | | |
| 5 | Separation of duties (verifier is not issuer) | on; the Super Admin is exempt, so with one admin it never blocks | | |
| 6 | Pro price and length | N500 for 3 calendar months, Lagos time, stacking | | |
| 7 | Telegram-only learner identity | yes | | |
| 8 | **Consent screen (plan N2 wants an explicit Accept)** | removed on your instruction; replaced by non-blocking `/privacy` and `/terms` and a notice version. **Have a Nigerian data-protection lawyer confirm this is enough under the NDPA, or restore a one-tap Accept.** | | |
| 9 | Tell learners that the payment administrator sees their Telegram ID and request | now stated in `/privacy` (needed for NDPA transparency) | | |
| 10 | **Minimum learner age** | not decided; the privacy text asks under-18s to use the bot with a parent or guardian's knowledge | | |
| 11 | Contact person for data requests | `SUPPORT_CONTACT` (empty = the MAYTECHNOLOGIES account) | | |
| 12 | Response deadline for data requests | suggest 30 days or sooner | | |
| 13 | Refund policy | **not written anywhere**; add a line to `/terms` once decided | | |
| 14 | Retention periods (logs, incident events, inactive accounts) | suggested 90 days, 180 days, 24 months | | |
| 15 | Gemini model | **verify**: list models for your Google project (`GET https://generativelanguage.googleapis.com/v1beta/models?key=...`), pick a Flash-class ID, record ID and date here | | |
| 16 | Daily AI caps | Pro 20 calls, Free 3 (`ai_daily_call_cap_*`); run `backend/tools/ai_cost_model.py` with real prices and lower the caps if the worst case is above your budget | | |
| 17 | Hosting | VPS + Docker Compose (`RUNBOOK.md`) or Railway (`DEPLOY_RAILWAY.md`) | | |
| 18 | Postgres and Redis | in the compose file (self-run) or the provider's | | |
| 19 | Bot usernames and descriptions (BotFather) | | | |
| 20 | Terms of Use and Privacy Notice approved | drafts in `bots/student_bot/legal_templates.py` | | |

## Channel and group module, Phase 0
See `docs/CM_PHASE0_NOTES.md` for the ten decisions taken (table prefix, audit reuse, Owner = Super Admin, "three retries" meaning, permission-backup rule, fail-open duplicate check, audit read rights, timezone gate). Still open from the build document: Saturday mock-test time, per-chat timezone, welcome and warning wording.

## Channel and group module, Phase 1
See `docs/CM_PHASE1_NOTES.md` (15 decisions). The main ones: no validation source is configured so every item is flagged until an admin approves it; staged parts are timed from the post start and land 1 to 3 minutes apart because the worker runs once a minute; at most one post per activity per local day; a message the bot lost track of is never sent again (the post continues, a warning says it is unconfirmed); one bot, one token; admin commands live in the student bot.
