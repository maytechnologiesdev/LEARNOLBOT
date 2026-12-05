# Audit of N1-N5, done while building N6

Method: read the build plan phase by phase, read the N5 code against each phase's SCOPE, TESTS and EXIT CRITERIA, ran every stdlib test suite, byte-compiled everything, ran the N5 checklist, grepped for known hazards.
Limit: nothing needing SQLAlchemy / FastAPI / aiogram / Celery / Redis could be executed (PyPI is blocked in the build sandbox).

## Fixed in this drop
| # | Phase | Finding | Fix |
|---|---|---|---|
| 1 | N4/N5 | **Redis client and asyncpg engine were process-wide singletons, but Celery tasks call `asyncio.run()` each time (a new event loop).** Reusing them on the second task in a worker fails with "attached to a different loop". Hits daily deliveries, expiry notices, admin alerts, and N6 broadcasts. | `get_kv()` and `get_async_engine()` now keep one instance per running loop (API: one; each task: its own) |
| 2 | N5 | Admin bot answered "You are not authorised" to strangers (plan N6: ignore silently, log) | Silent + throttled log |
| 3 | N1/N5 | Super Admin row was not tied to `SUPER_ADMIN_TELEGRAM_ID` after seeding; rotating the ID left the old owner active | Checked on every update, fails closed |
| 4 | N1 | `system_logs` table existed but nothing wrote to it | `DbLogHandler` (WARNING+, redacted, self-disabling if the DB is down) |
| 5 | N4/N5 | `/errors` and `/error` required `content.review` in the middleware, so a role with `incidents.read` was refused | Mapped to `incidents.read` |
| 6 | N1/N4 | Severity "critical" could never occur; incident alerts only wrote a log line (plan N6) | Impact-based escalation + deduplicated Telegram alert |
| 7 | N4 vs N6 | `/error` showed stack traces in Telegram | Off by default (setting) |
| 8 | N5 | Plan N6 exit criterion needs verify / issue in the bot; bot had lists only | Added with Confirm cards |
| 9 | N1 | Production start-up did not warn about a missing admin bot token / secret / Super Admin ID | Added; admin Bot session closed on shutdown |
| 10 | tests | `conftest` TRUNCATE list lacked the N6 tables; N5 test asserted the old default permission | Updated |
| 11 | docs | README header still said "Phase N3" | Updated |

## Open items found (not code defects you can fix by building)
| Phase | Item | Why it matters |
|---|---|---|
| N0 | No `decisions.md`, model check, cost model, ToS/Privacy drafts were in the zip | N0 exit criteria cannot be signed off from the code |
| N2/N5 | No consent screen and no notice that the payment admin sees the Telegram ID (owner instructions) | NDPA 2023 expects a notice; legal risk before launch |
| N3 | Seed bank is 34 words; launch needs 300+ per level for L1-4 and 150 for L5, human-reviewed | Learners will run out of words |
| N3 | Seed IPA / etymology written by the build | Must be checked by a person |
| N2 | 31-question placement bank written by the build | Human review before launch |
| N2/N3/N4/N5 | DB tests, migrations 0001-0005, aiogram handlers, Celery, `docker compose up`, CI **never run** | The first real run will find framework-level bugs |
| N4 | Load test for 5,000 learners (plan test) not present | N7 |
| Docs | `TECHNICAL_SPEC` still not written (definition of done E1) | Before sign-off |
| N1 | `tests/test_queue_interface.py` needs `pydantic_settings` (not in the sandbox); `test_n2_pure` has one parametrized test that needs real pytest | Environment only |

## Recommended first-run order on your machine
1. `docker compose up -d postgres redis`, `pip install -r backend/requirements-dev.txt`
2. `cd backend && TEST_DATABASE_URL_SYNC=postgresql+psycopg://learnol:learnol@localhost:5432/learnol pytest`  (fixes will concentrate in N2-N6 DB tests and migrations)
3. `alembic upgrade head`, start the stack, `python -m bots.set_webhook --admin`, open the admin bot and run each command once
4. Force an error and check: incident row, friendly message, redacted log line, and (after 5 learners) a critical alert
