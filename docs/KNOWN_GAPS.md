# Known gaps after phase N7 work (2026-11-04)

## N7 launch hardening: what was built and what is still open
Built and tested here (stdlib tests, PostgreSQL 16 for the SQL and shell scripts): security-headers middleware (HSTS in production);
`docker-compose.prod.yml` + `Caddyfile` (automatic HTTPS, only Caddy exposed, passwords on Postgres/Redis, `/internal/*` and
`/health/deep` hidden); `scripts/db_roles.sql` (limited runtime role, checked: can insert, cannot TRUNCATE or CREATE);
`scripts/backup.sh` (AES-256, self-verifying) and `scripts/restore_drill.sh` (timed, tested, fails on a wrong passphrase);
`scripts/deploy.sh` with rollback; `HEARTBEAT_PING_URL` dead-man's-switch; `/privacy` and `/terms` (draft text, notice version);
database URL normalisation for Railway/Heroku-style `postgresql://` URLs; CI `security` job (gitleaks, pip-audit);
`RUNBOOK.md`, `PRIVACY_PROCEDURES.md` (export, delete, breach), `DEPLOY_RAILWAY.md`, `decisions.md`, `LAUNCH_CHECKLIST.md`,
`tools/ai_cost_model.py`. Two quiz types added: `matching` and `sentence_completion`. Seed bank: 34 -> 234 words.

| Item | Status | Note |
|---|---|---|
| **Nothing run against real SQLAlchemy / FastAPI / aiogram / Celery / Alembic** | The build sandbox could not install packages | run `LAUNCH_CHECKLIST.md` section B first |
| Seed bank size | 234 words (45 / 45 / 46 / 46 / 52 per level) against a target of 300 per level for 1-4 and 150 for level 5 | fill with the admin generator and review every word |
| Seed words were written by the build, not an editor | IPA and wording unverified | a person must read them before publishing |
| Audio (send once, reuse `telegram_audio_file_id`) | Not built; there is no audio source (TTS or recordings) | needs a decision on where audio comes from |
| Consent screen | Still removed; `/privacy` + `/terms` are non-blocking drafts | lawyer review (decisions.md #8) |
| Minimum learner age, refund policy | Not decided | decisions.md #10, #13 |
| Load test (5,000 learners at one delivery time; webhook) | Not run | needs the real stack |
| Per-IP login throttle on `/admin/login` | Not built (account lock-out exists) | put a rate limit at the proxy or build in L5 |
| Dependency and secret scan | CI job added, not yet run | first CI run |
| Dead-letter replay | Manual (payloads are redacted); guided screen is L6 | RUNBOOK section 3 |
| Pilot (20 to 50 learners, two weeks) | Not done | LAUNCH_CHECKLIST F |
| Everything in Track 2 not mentioned above | Not built | see docs/AUDIT_N1_N6.md |

# Earlier notes (phase N6)

## Post-N6 diagnosis fixes (2026-11-03)
* Migration 0001 built `incidents` / `incident_events` from the live models, so 0004 and 0006 failed on a fresh database with "column already exists". 0001 now writes both tables in their N1 shape; `tests/test_migration_freeze_pure.py` guards it. The same SQL sequence (0001 -> 0004 -> 0006 -> back down) was run on PostgreSQL 16; the Alembic chain itself is still unrun.
* A blank `KEY=` in `.env` (e.g. `SUPER_ADMIN_TELEGRAM_ID=`) no longer breaks `Settings()` (`env_ignore_empty=True`).
* `ruff` is clean with a pinned rule set (`backend/ruff.toml`).

## Phase N6 (minimal administration): see docs/PHASE_N6_NOTES.md and docs/AUDIT_N1_N6.md
| Item | Status | Hook / note |
|---|---|---|
| Nothing run on Postgres via SQLAlchemy / FastAPI / aiogram / Celery | 33 N6 + earlier stdlib tests pass; migration 0006 SQL run on PG 16; `tests/test_n6_db.py` and the real Alembic chain NOT run | run pytest with `TEST_DATABASE_URL_SYNC` |
| Broadcast: scheduling, opt-out, retry of failed recipients | Not built | L7 |
| High-severity alerts, assign / notes, dashboards for incidents | Only critical alerts + open/investigating/resolved | L6 |
| Web dashboard still has one account; more admins can only be added in the database | | L5 |
| `system_logs` retention | None yet | N7 / L8 |
| Settings stored as JSON cannot be edited from the bot | | website / migration |
| Consent / notice (NDPA), ID-sharing notice (N5.3) | Notice now in `/privacy` (includes the payment-administrator sharing); consent screen still removed | decisions.md #8, #9 |

# Earlier phases (N5 and before)

## Phase N5 (subscriptions, payments, admin website): see docs/PHASE_N5_NOTES.md
| Item | Status | Hook / note |
|---|---|---|
| Nothing run on Postgres/FastAPI/aiogram/Celery | 52 stdlib N5 tests passed; `tests/test_n5_db.py` and migration 0005 NOT run | run pytest with `TEST_DATABASE_URL_SYNC` |
| Admin bot verify / issue | Website only; bot has lists + lock-reset button | N6 |
| Web admin accounts | One seeded account (MAYTECHNOLOGIES); no add-user UI, no MFA, no per-IP login throttle | L5 |
| Privacy notice (NDPA) | Learners are not told who sees their Telegram ID (owner instruction) | N0 / N7 |
| Payment gateway | Manual only; `PaymentProvider` interface exists | later |
| Broadcast, stats, user suspend/grant UI in bot | Not part of N5 | N6 |

# Known gaps after phase N3 (N2 items kept below)

## Phase N3 (vocabulary content): what was built and how it was checked
Run in the build sandbox (stdlib only; no SQLAlchemy/FastAPI/aiogram/Postgres/httpx/pytest):
- PASSED: 34 stdlib-only tests in `tests/test_n3_pure.py` (level bands up to 31 letters, beginner-safe visibility, text
  complexity, validators, schema, duplicates, state machine, planner, prompt, generation engine against fake models
  including a model "stuck on simple English", importer, Gemini HTTP mapping with a fake client, admin command parsing).
  The starter seed (34 words, 3-31 letters) validates against the real rules.
- NOT RUN: `tests/test_n3_db.py`, migration 0003 up/down, `VocabularyService`, Celery tasks, the admin bot (aiogram),
  the admin webhook, a real Gemini call. Expect small framework-level fixes on first run.

| Item | Status | Hook / note |
|---|---|---|
| Seed bank | STARTER ONLY: 34 words. Launch needs 300+/level for L1-4 and 150 for L5, human reviewed | `app/vocabulary/seed/` |
| IPA, etymology, usage notes in the seed | Written by the build; must be checked by a person | |
| Gemini model id | `GEMINI_MODEL_ID` is config; use the id verified in N0, none is hard-coded | |
| Frequency data | Optional `wordfreq`; without it classification uses length + admin level only (reported as no zipf) | `difficulty.py` |
| Level length ceilings | Defaults 7/10/13/17/31, tunable in `vocab_level_max_length`; Level 5 always 31 | `level_policy.py` |
| Guided word-creation form in the admin bot | Not built: words come from generation, import, or `/edit` on queued words | N6 can add a form |
| Admin bot permissions | Uses `content.review`; `/generate` additionally needs a Gemini key set | N6 |
| Second-model classification, trust score, auto-publish | Deferred (L2). `words.trust_score` column exists, unused | |
| Learner read path | `VocabularyService.learner_visible_filter` is built and tested; N4 must use it | N4 |
| Serverless batches | `vocab_generation_batch_size` (use 5); each step enqueues the next | L9 |

## N2 verification status (be honest)
Run in the build sandbox (no network, no FastAPI/SQLAlchemy/aiogram/Redis/Postgres):
- PASSED: 34 new stdlib-only tests (message splitting, escaping, KV/locks, update dedup, rate limiter, webhook-secret rule,
  sender retry_after/blocked-user handling with a fake bot, placement engine and flow, preference validation, callback
  size limits, template escaping) plus the 9 N1 pure tests. All files byte-compile.
- NOT RUN: tests/test_n2_db.py, tests/test_n2_api.py, migrations 0001/0002 up/down, the migration-vs-models drift test,
  aiogram handlers/middleware/dispatcher, the webhook against a real Telegram, `docker compose up`, CI.
  Run all of these before declaring N2 done. Expect to fix small framework-level details on first run.

## Open items
| Item | Status | Hook / note | Phase |
|---|---|---|---|
| Free daily word limit | ASSUMED 5 (`free_daily_word_limit` in system_settings) | Owner must confirm the real value | before N2 sign-off |
| Placement question bank | 31 questions written by the build, English vocabulary assumed | `placement_bank.py`; human review required, bump `BANK_VERSION` on edits | before launch |
| Terms, Privacy Notice and consent | REMOVED at the owner's request: no consent screen, no consent table, no versions. Learners are created on first /start | Reconsider before launch: NDPA 2023 expects a lawful basis/notice for personal data | N0 / N7 |
| "Fast acknowledgement" | Updates are processed inline in the webhook request (handlers are quick); slow work must be enqueued | Required for AI/broadcast features | N4+ |
| Hard crash mid-update | A killed process leaves the dedup key "processing" for 60 s; a duplicate arriving inside that window is dropped | Acceptable for v1 | N7 |
| Provisional level confirmation | Level is always provisional; nothing confirms it yet | `LevelHistory.source`, `level_provisional` | N4 |
| Retake placement / typed delivery time | Not built (presets only) | Settings callbacks `s:t:<HHMM>` | N4 |
| Admin bot webhook route | Config fields exist (`TELEGRAM_ADMIN_WEBHOOK_SECRET`); route not built | Same pattern as student route | N6 |
| Learner data export / deletion | Group-module records: built (Phase 8, `/deletemydata`, Data page). Learner-bot tables: still the manual procedure; no learner self-export | `docs/PRIVACY_PROCEDURES.md` | L8 |
| Serverless queue/scheduler | Stubs raise NotImplementedError | | L9 |
| Incident alerts to Telegram | Log line only | `incidents/alerts.py` | L6 |
| Docs: TECHNICAL_SPEC | Not written (SECURITY, API, DATABASE_SCHEMA added in N2, brief) | | before N2 sign-off |
| Owner demo and sign-off | Pending | | |

## Changes to N1 that you should know about
- Migration 0001 is now FROZEN to the N1 schema (it previously called `metadata.create_all` for every table, which would
  have collided with 0002). Existing N1 databases upgrade cleanly with `alembic upgrade head`.
- `bots/error_handler.py` now also answers the callback query so button spinners stop.
- `tzdata` added to requirements (slim Docker images ship no timezone database).

## Channel and group module, Phase 3
See `docs/CM_PHASE3_NOTES.md` (21 decisions). The main ones: every question is a non-anonymous quiz poll answered by choosing an option (the group is locked in class); how long a poll stays open is a new setting (`question_seconds`, 60); re-teach content comes from the plan (no AI generation yet); a poll the bot lost track of is voided, not re-sent; a session whose group gate closes is paused by the watchdog, never left running; the time limit ends a session as unfinished and `remaining_plan` is ready for Phase 4's carry-over. The webhook must be registered again (`poll_answer`).

## Channel and group module, Phase 4
See `docs/CM_PHASE4_NOTES.md` (25 decisions). The main ones: lessons are written or AI-drafted and then approved by an admin; the class is one Phase 3 session (carried-over sections first, today's lesson, a final assessment that does not re-teach); the group is locked with the original permissions saved first and is unlocked by the end of the class, the minute reconciler, the startup recovery or **Unlock now**; unfinished work carries over once and a section unfinished twice is dropped for the take-away summary; mistake analysis is rule-based, stores no learner anywhere, shows an example only after it has been seen twice, and sends a capped private correction only to learners who started the bot. Open: the take-away button and the morning review's content (Phase 5), whether to add a model to the mistake analysis. Not run in the sandbox: the SQL layer, the migration, aiogram calls.
## Channel and group module, Phase 5
See `docs/CM_PHASE5_NOTES.md` (22 decisions). The main ones: one assignment per class, made by a keyed job and chosen from approved questions (the lesson's new optional `practice` bank, then spare and repeated class questions), never written by a model at run time; the size follows the table, the targets follow the class's weak concepts and the sections that were never reached; the button is a deep link, only group members who tap receive anything, and answers are marked at once by a rule but explained the next morning; the 05:00 review is safe to repeat, posts an aggregate-only group review, queues one private result per learner (never sent twice) and hands the weak concepts to the topic selector; a concept is weak for the group only when 5 learners answered on it. Open: whether a late tap may still do the assignment, whether to show answers at once, an AI top-up with admin approval. Not run in the sandbox: the SQL layer, the migration, aiogram calls and the dashboard routes.

## Channel and group module, Phase 6
See `docs/CM_PHASE6_NOTES.md` (20 decisions, 4 questions). The main ones: Sound of the Day is a third kind in the Phase 1 pipeline (six channel parts with audio, a quick poll from the first assessment question); the group lesson runs 15 minutes after the post on the Phase 3 engine with a three-hour cap; a cut-off lesson's exact place is saved in `cm_sound_progress` and the next lesson finishes it first without repeating completed sections, at most twice before an admin decides. Not run in the build sandbox: `tests/test_cm6_db.py`, migration `0013`, real Telegram audio. No audio is created by this phase (editors supply file IDs or links).

## Channel and group module, Phase 7
See `docs/CM_PHASE7_NOTES.md` (18 decisions, 4 questions). The main ones: a test is taken privately and is not a session (the group is never locked); a test opens at its time and can be started until its window closes (that is the missed-test rule); results are released when the window closes or by an admin; questions come only from lessons taught in the cycle, weighted toward low mastery; an examination's sections are the cycle's weeks; the mock test time and the first examination date are still open (nothing is held until they are set). The SQL layer and `tests/test_cm7_db.py` were not run in the build sandbox. Not done: opting out of the leaderboard per learner, a reminder before the window closes, tests for learners outside the group.


## Channel and group module, Phase 8
See `docs/CM_PHASE8_NOTES.md` (22 decisions, 4 questions). The main ones: weekly (Monday to Sunday) and monthly reports are made the day after a period ends at a report time that defaults to 18:00; a report covers only learners who answered; strengths, weaknesses and trends use the Phase 3 rules; the leaderboard ranks by correct answers (or accuracy with a minimum) and shows a score beside a name; the group analytics hold counts only; retention (12 months, per group, daily at 02:30 UTC) summarises periods before it removes learner rows; deletion on request removes the group-module records in one transaction and is logged, with a replay for restored backups. Not done: opting out of the leaderboard, deleting the learner-bot account in the same step, removing already-posted Telegram messages, rate-limit handling when many private reports go out at once (a few hundred learners take several minutes). The SQL layer, migration `0015`, `tests/test_cm8_db.py`, the routes and the bot handlers were not run in the build sandbox.

## Channel and group module, Phase 9
See `docs/CM_PHASE9_NOTES.md` (7 decisions, 3 questions). Sends are spaced across chats (1 a second to a chat, 18 a minute to a group, 25 a second overall) and a busy minute defers a job without using a retry; the failure drills kill the process at every call to Telegram in a class day, its lock and a mock test, and found and fixed four things (a message left "sending" with no alert, test time lost to an outage, locks missing from the audit log, Check now not audited); the Health Centre raises an alert for each of 22 failure types, shows the next 24 hours and 7 days as ready, at risk or blocked, and the Launch page holds the checklist, the drill record and the pilot week. Not done: a learner's tap arriving while the server dies is not in the automatic drills; retention runs, reports and the take-away have no preflight of their own; only the Owner is told of a critical alert. Not run in the build sandbox: the SQL layer, migration `0016`, the routes, a real Redis and real Telegram.


## One bot (admin bot merged into the learner bot)
- Not run on a real stack: the admin routers' filter and inner middleware under aiogram, owner binding on PostgreSQL, migration 0018. See `docs/ONE_BOT_NOTES.md`.
- Old documents (`PHASE_N3/N5/N6_NOTES`, `N6_CHECKLIST`) still describe the separate admin bot; they are history. `/word` (admin) is now `/vocab`.
