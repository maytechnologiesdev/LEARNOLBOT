# Phase N4 + L4 + error audit: what was built, what was not

Built on `learnol_phase_N3`. Because N4, N5 and L1 were missing from that zip, this drop contains N4 (full learning loop),
a **minimal** L4, and the error audit you asked for. Migration: `0004_learning_loop_ai_audit`.

## Error audit (users never see backend errors)
* Learners only ever receive `to_user_message(exc)` (a fixed friendly text). A static test scans the bot sources for any
  path that could put exception text in a reply.
* Every non-user error is stored as an incident event with: **time**, **issue**, exception type, redacted traceback,
  correlation ID, **Telegram ID**, **what the user was doing** (`activity`), update kind, and the **friendly message they saw**.
* Activity is derived from the command or button prefix only. Typed text, button ids and UUIDs are never recorded.
  Handlers can set a more specific label with `set_activity(...)` (done for quiz, sentence, tutor, delivery).
* Where to read it today: admin bot `/errors`, `/errors today`, `/errors user <id>`, `/error <id>`;
  signed API `GET /internal/admin/errors` for the L5 dashboard to consume.
* Background jobs and API errors are audited the same way (`activity` = job name or `METHOD /path`).

## N4
Distribution engine (no repeats, topic diversity, next-level share, free cap), word cards (4 pages, level-aware), daily
delivery with local-time slots and `delivery_log` idempotency, quizzes (6 objective types, scored in code), SM-2 style
revision with reminders, streaks, achievements, promotion rules (never from one quiz, no auto-demotion), `/progress`.

## L4 (minimal)
Sentence feedback with 5 scores, cached deep explanations for Levels 4-5, one cached AI advanced question per Advanced/Expert
word, Pro tutoring with cached hints. Daily AI caps per tier (learner's local day). AI failure => incident + friendly fallback
(quiz, or the stored non-AI "deeper" page); progress is never lost.

## Not done / assumptions (please confirm)
1. **N5 tiers do not exist.** `pro_telegram_ids` (a setting) is a temporary stand-in. N5 replaces `resolve_tier` only.
2. **L1 gateway is a thin seam** (`ai/gateway.py`): kill switch, caps, bounded retries. No usage logs, budgets or key failover yet.
3. Quiz types *matching* and *sentence_completion* are now built (post-N6): matching offers four different pairings as the four buttons, so no new UI is needed. `learning_history` table skipped:
   `quiz_attempts` + `user_words` carry that data. `daily_lessons` merged into `delivery_log`.
4. Level-appropriate wording of cards is templated (short for L1-2, richer for L3+), not AI-written.
5. Advanced-question top-up calls the model during `/quiz` start for the first Advanced learner who needs it (once per word,
   then cached). Not counted against the learner's cap. A pre-generation job is the better long-term fix.
6. Sentence text is stored in `sentence_attempts` (sanitised). Privacy tooling (L8) should include it in export/delete.
7. **Nothing was run against PostgreSQL, Telegram or Gemini.** Only stdlib-pure tests ran (114 passing, incl. N2/N3).
   Run `pytest` with `TEST_DATABASE_URL_SYNC` set to exercise `test_n4_db.py` and the migration.
8. The admin dashboard is L5/L6. The audit data and API are ready for it; there is no web UI yet.
