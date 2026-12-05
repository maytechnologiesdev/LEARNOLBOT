# MAY LEARNOL OL-1.0.1 - Phase N6 (Minimal administration)

    cp .env.example .env     # fill in secrets, SUPER_ADMIN_TELEGRAM_ID, bot token, webhook secret
    docker compose up --build

Local development (no HTTPS needed, development only):

    cd backend && PYTHONPATH=..:. python -m bots.run_polling

Production / staging (webhook behind HTTPS reverse proxy):

    cd backend && PYTHONPATH=..:. python -m bots.set_webhook     # registers URL, secret and /commands
    cd backend && PYTHONPATH=..:. python -m bots.set_webhook --delete

Tests:

    cd backend && pip install -r requirements-dev.txt
    pytest                                                     # pure tests always run
    TEST_DATABASE_URL_SYNC=postgresql+psycopg://learnol:learnol@localhost:5432/learnol pytest   # + DB / API tests

What a learner can do now: /start (account created -> 10-question placement -> provisional level),
/level, /settings (delivery time, timezone, daily words, reminders), /help.
See docs/KNOWN_GAPS.md for what is deliberately not done, and docs/ for schema, API and security notes.

## Phase N3: vocabulary (admin commands in the one bot)
Set `GEMINI_API_KEY`, `GEMINI_MODEL_ID`, then:

    cd backend && alembic upgrade head
    PYTHONPATH=..:. python -m bots.set_webhook
    PYTHONPATH=..:. python -m app.vocabulary.seed.load_seed app/vocabulary/seed/starter_seed_v1.json

Admin commands: /review /generate /jobs /inventory /publish /edit, and a .csv/.json file captioned /import.
Levels and word length: L1 up to 7 letters, L2 10, L3 13, L4 17, L5 up to 31. See docs/VOCABULARY_LEVELS.md.

## Phase N5: subscriptions, payments and the admin website
Learners: `/upgrade`, `/activate CODE`. Admin website at `/admin` (username `MAYTECHNOLOGIES`): payments, codes, subscriptions, locked learners,
price and limits, audit. Set `ADMIN_WEB_SESSION_SECRET` and `ADMIN_WEB_INITIAL_PASSWORD` (once), then `alembic upgrade head`.
Details, deviations and what is unverified: `docs/PHASE_N5_NOTES.md`. Checklist: `python backend/tools/verify_n5_checklist.py` -> `docs/N5_CHECKLIST.md`.

## Phase N6: run the service from the bot (one bot for everybody)
Set `OWNER_TELEGRAM_USERNAME` (or `SUPER_ADMIN_TELEGRAM_ID`), then `alembic upgrade head` and `python -m bots.set_webhook`. The owner opens the bot and sends /start: the account is bound as the owner. `/admin` then shows the menu. See `docs/ONE_BOT_NOTES.md`.
Commands: /admin /stats /users /pending /verify /subscriptions /codes /locked /vocab /broadcast /broadcasts /system /set /logs /incidents /errors /cancel.
Everything sensitive asks for Confirm first. Details, deviations and what was NOT run: `docs/PHASE_N6_NOTES.md`; audit of N1-N5: `docs/AUDIT_N1_N6.md`;
checklist: `python backend/tools/verify_n6_checklist.py` -> `docs/N6_CHECKLIST.md`.

## Channel and group module
Phase 0 (foundations): `docs/CM_PHASE0_NOTES.md`. Phase 1 (Word and Idiom of the Day in @MAYLEARNOLS): `docs/CM_PHASE1_NOTES.md`; dashboard at `/admin/cm/channel/`. Phase 2 (group onboarding and settings): `docs/CM_PHASE2_NOTES.md`; dashboard at `/admin/cm/groups/`. After deploying Phase 2 run `python -m bots.set_webhook` once. Phase 3 (teaching and assessment engine): `docs/CM_PHASE3_NOTES.md`; dashboard at `/admin/cm/sessions/`. After deploying Phase 3 run `python -m bots.set_webhook` again (it now requests `poll_answer`). Phase 4 (daily class programme, classroom lock, mistake analysis): `docs/CM_PHASE4_NOTES.md`; dashboard at `/admin/cm/classroom/`. No webhook change is needed for Phase 4. Phase 5 (take-away assignments and the next-day review): `docs/CM_PHASE5_NOTES.md`; dashboard at `/admin/cm/assignments/`. Run `alembic upgrade head` (0012); no webhook change is needed for Phase 5. Phase 6 (Sound of the Day, channel post with audio and the interactive group lesson): `docs/CM_PHASE6_NOTES.md`; dashboard at `/admin/cm/sounds/` and the Sounds tab of `/admin/cm/channel/`. Run `alembic upgrade head` (0013); no webhook change is needed for Phase 6. Phase 7 (Saturday mock tests and three-weekly examinations, taken privately with a timer): `docs/CM_PHASE7_NOTES.md`; dashboard at `/admin/cm/tests/`.

Channel and group module, Phase 9 (hardening and launch): `docs/CM_PHASE9_NOTES.md`, `docs/FAILURE_DRILLS.md`. Dashboard: Health, Recovery and Launch pages under `/admin/cm/launch/`. Migration `0016`.
Admin Audit & Health Centre (on top of Phase 9): `docs/CM_AUDIT_HEALTH_NOTES.md`. Migration `0017`.
