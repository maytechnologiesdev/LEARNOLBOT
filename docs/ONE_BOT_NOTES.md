# One bot: the admin bot is merged into the learner bot

Before: two Telegram bots (the learner bot and an admin bot, each with its own token, webhook route and secret).
Now: **one bot, one token, one webhook** (`/telegram/student/webhook`). The owner and other administrators use the same bot the learners use.

## How the owner is recognised
1. `.env`: `OWNER_TELEGRAM_USERNAME=@YourUsername` (case and `@` do not matter).
2. The first time that account writes to the bot **in a private chat**, its numeric Telegram ID is bound as the owner (table `bot_owner`, audit `admin.owner_bound`, Super Admin role). The bot tells that account once: "You are the owner of this bot."
3. From then on **only the numeric ID decides**, on every message and button press. If the owner renames themselves nothing changes. If someone else takes the old username they are refused and a `owner_username_used_by_another_account` line is logged.

Why not trust the username forever: a Telegram username can be changed or released and then taken by a different person. Used once to find the owner, then replaced by the ID, it gives you the convenience you asked for without that hole.
`SUPER_ADMIN_TELEGRAM_ID`, if you set it, is the stronger authority: it wins, nothing is bound and the username is not used (existing deployments keep working unchanged).

**Before the owner's first message** nobody is the owner. Do it right after deploying; the first private message from the named account binds it. Until then owner alerts wait (nothing is counted as failed).
**Lost account or a new account:** on the server, `python -m bots.owner show` and `python -m bots.owner reset`; then the new account (with the username set in `.env`) writes to the bot and is bound.

## What an administrator sees
- Learners never see admin commands, and a learner who types one gets the ordinary "I did not understand" reply (the attempt is logged, throttled, without what they typed).
- `/start`, `/help`, `/word`, `/settings`, `/quiz` and every other learner command work **for everybody, the owner included** (the owner is also a learner).
- **Renamed:** the admin vocabulary menu is now **`/vocab`** (it was `/word`, which is the learner's "today's words"). `/admin` is the admin menu; `/start` and `/help` are no longer admin commands.
- The admin commands are unchanged otherwise: `/stats /users /pending /verify /subscriptions /codes /locked /vocab /review /generate /inventory /publish /import /broadcast /broadcasts /system /set /logs /incidents /errors /cancel`, and `/channel` for the channel and group module.
- Administration works in private chats only. An administrator doing administration is not stopped by maintenance mode or a learner suspension.
- Permissions are checked on every update and button press, exactly as before. A real administrator without the permission gets one short refusal.

## What changed in the code
| Where | Change |
|---|---|
| `app/administration/owner_rules.py`, `owner.py`, `owner_models.py`, migration `0018` | The pure rule (who is the owner, when to bind), the binding, `python -m bots.owner` |
| `bots/student_bot/admin_access.py`, `bots/admin_bot/routing.py` | Who is an administrator and which updates are administration; the filter and the per-update permission check on the admin routers |
| `bots/student_bot/middleware.py` | Identifies the sender first; learner gates (maintenance, suspension) apply only to learner updates |
| `bots/student_bot/dispatcher.py` | Mounts the three admin routers behind that filter, before the learner routers |
| `bots/admin_bot/dispatcher.py`, `middleware.py` | **Deleted** (the package stays: its handlers are the ones mounted) |
| `app/api/routes/telegram.py`, `app/main.py`, `bots/set_webhook.py` | The admin webhook route, its secret check and `--admin` are gone; `--retire-admin` removes the old bot's webhook |
| `app/subscriptions/tasks.py` | Owner alerts are sent through the one bot to the resolved owner ID |
| `app/cm/store.py` | The channel-module "Owner" role uses the same resolved owner |

## Moving an existing installation
1. Set `OWNER_TELEGRAM_USERNAME` (or keep `SUPER_ADMIN_TELEGRAM_ID`), run `alembic upgrade head` (0018), deploy.
2. The owner sends /start to the bot. Check with `python -m bots.owner show`.
3. Remove the old bot's webhook: keep `TELEGRAM_ADMIN_BOT_TOKEN` for one run of `python -m bots.set_webhook --retire-admin`, then **revoke that token in BotFather** and delete it and `TELEGRAM_ADMIN_WEBHOOK_SECRET` from `.env`.
4. Re-run `python -m bots.set_webhook` (the one bot).

## Not verified here
The sandbox has no aiogram, SQLAlchemy, PostgreSQL or Telegram. The pure rules and the wiring (read as source) are tested (`tests/test_one_bot_pure.py`, 18 tests; the whole pure suite and the N5/N6 verifiers pass). **Not run:** the aiogram filter and inner middleware on the admin routers (whether `router.message.filter(...)` and a router-level middleware behave as written when an update falls through to the learner routers), the owner binding against PostgreSQL, migration 0018, and a real Telegram conversation. Walk it on a test bot first: owner /start, `/admin`, a second account typing `/stats`, a rename of the owner's username.
Known trade-off: a person who knows the owner's username could bind first if they could take that username before the owner ever writes to the bot. Write to the bot yourself right after deploying.
