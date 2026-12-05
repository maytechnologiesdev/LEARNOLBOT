# Channel and group module, Phase 2 (group onboarding and group settings)

A group the bot is added to is registered with its own settings, welcomed once, checked (is the bot an admin with the rights it
needs?), and stopped when the bot is removed or loses those rights. Admins run all of it from **Groups** in the dashboard.

## Set up in this order
1. Deploy. `alembic upgrade head` (migration `0009`, one new table, `cm_group_settings`; nothing existing changes).
2. **Run `python -m bots.set_webhook` once** (from `backend/`, `PYTHONPATH=..:.`). Until now the webhook asked Telegram for `message` and
   `callback_query` only. Telegram sends joins, promotions and removals as `my_chat_member`, which is now requested too. Without this
   step no group event ever arrives. The hourly check raises a critical alert (`webhook_missing_updates`) if it was not done.
3. Within a minute of the worker running, the existing group (@maylearnol) is checked. The Overview shows it amber ("not checked yet"), then green.
4. Open **Groups**, open the group, set its **timezone** (no schedule runs without one) and read the **welcome message**.
5. Replace the **draft welcome wording** (see "Still open").

## What was built (against the Phase 2 list)
| Requirement | Where |
|---|---|
| Bot added to a group registers it in `cm_chats` and its settings row with defaults | `group_flow.on_membership`, `group_store.SqlGroupRepo.register` |
| Welcome sent once; a repeated update sends no second | claimed atomically before sending (`claim_welcome`: one `UPDATE ... WHERE welcome_sent = false`) |
| Welcome states that group messages are analysed | default text; every edit must still say it (`group_rules.validate_welcome`) |
| Preflight on join: admin? rights? receives messages? | `group_flow.preflight`, `group_rules.evaluate`, gateway `group_rights` |
| A failure raises an alert and a short message in the group asks its admins | alerts `group_not_admin`, `group_missing_permissions`; one message per distinct problem (`request_key`) |
| Removal or loss of admin rights is detected, automation stops until the preflight passes | `my_chat_member` handler + hourly check; the **job gate** (below) |
| Event written to the activity log | `group.registered`, `group.welcome_sent`, `group.removed`, `group.preflight_failed`, `group.preflight_passed` ... |
| Groups page: list, welcome edit, welcomes on/off, activate/deactivate, per-group schedule, timezone, threshold, assignment table, disconnect | `/admin/cm/groups/`, `admin_web/cm_groups_router.py` |
| Disconnect stops all its jobs | status `disconnected` closes the gate, and every pending or retrying job is cancelled |

## How "automation stops" works: the job gate
`group_rules.automation_gate(...)` returns a reason, or None. A group's automation may run only when its chat status is `active`,
management is on, **and** the last preflight passed. `jobs.run_due` now takes a `gate`, and `tasks._run_due` passes one that asks this
for every job that belongs to a group. A refused job is **cancelled with the reason** (not failed, so no retries and no alert per job).
Only `group.preflight` and `group.welcome` bypass it (they are what re-open it). **Phases 3 to 9 need do nothing to be stopped**; they
should still re-check live rights at the start of a class (Phase 4) as the Health Centre section says.
A job whose time falls inside an outage is cancelled, not delayed: if the bot is fixed at 06:55, the 07:00 class runs; if it is fixed at 07:05, that day's start job is gone.

## Decisions I made (change any of them)
1. **`group_settings` is split, not duplicated.** The document lists `schedule_overrides`, `mastery_threshold`, `assignment_table`
   and `timezone` as columns. They already exist as Phase 0 layers (the chat's rows in `cm_settings`, and `cm_chats.timezone`),
   and the scheduler reads them there. A second copy would drift. `cm_group_settings` holds what is new: `active`, `welcome_enabled`,
   `welcome_text`, `restriction_enabled`, plus the gate state (`ready`, `state`, `bot_status`, `missing`, `checked_at`, `request_key`, `added_by`).
   The Groups page shows both together and says where each value comes from (default, global, this group, override).
2. **A group added by someone who is not an admin is registered but switched off, and gets no welcome** until an admin activates it
   (then the welcome is queued). The document says any group that adds the bot is registered automatically; I kept that, but anyone can add a
   Telegram bot to any group, and an unwanted group should not start receiving lessons. An info alert tells you it is waiting. Switch it
   the other way with the global setting `group.activate_any_adder`. "Admin" means the Owner (`SUPER_ADMIN_TELEGRAM_ID`) or anyone in the cm admin list.
3. **The welcome is once per group, ever.** Removing and re-adding the bot does not send another. To send it again, use **Send the welcome now**.
4. **The welcome is not sent automatically for the group already connected** (@maylearnol): there is no join event, and a surprise
   message at deploy time seemed worse than a button. Use **Send the welcome now** if you want it.
5. **A welcome that may have arrived is never sent again** (same rule as Phase 1's channel messages): an info alert says so. One
   Telegram certainly refused is given back and can be sent later.
6. **What "needed permissions" means:** *delete messages* and *pin messages* always; *restrict members* only while the classroom lock is on
   for that group (a switch on the Groups page, default on). "Receives messages" = the bot is an administrator (it then gets every message regardless of privacy mode).
7. **Severity.** A failure in an active group is **critical** (the Owner is messaged, and again hourly while it persists); in a group nobody activated it is a warning.
8. **Hourly check.** Each connected group gets one keyed preflight job per hour (`{chat}:{date}:group.check.HH`), so a change whose update was lost is still found. Groups switched off are not checked.
9. **Telegram unreachable is not an answer.** If Telegram cannot be asked, the gate stays as it was and a warning `group_check_failed` is raised.
10. **Disconnect is refused while the group is locked** (an unrestored permission backup exists), so a disconnect can never leave learners unable to write. Reconnecting leaves the gate shut until a preflight passes.
11. **Per-group schedule is checked as a whole.** Review must be earlier than the reminder, and the reminder earlier than the class start; a change that breaks that is refused and nothing is saved.
12. **Who may do what.** Activate, deactivate, disconnect, reconnect, welcome on/off and send, lock on/off, Check now: Owner and Moderator (`group.manage`). Edit the welcome text: Owner and Editor (`content.manage`). Schedule, timezone, threshold, table: Editor and Owner (`schedule.manage`); overrides: Owner and Moderator.
13. The Overview "Chats" tile no longer counts a **disconnected** chat as a fault (it is deliberate); a **removed** one still is.
14. Only groups and supergroups are handled. The bot being removed from the **channel** is still caught by Phase 1's preflight, not by a membership update.

## Still open from the document (do not guess)
- **The approved welcome wording.** The document says it is "the text approved in the spec", but that text was not in the files supplied. The default
  is **my draft** (marked as such on the Groups page). It already says messages are analysed to improve the lessons. Send me the approved text, or paste it into each group's page.
- Wording of the "please grant this permission" message (draft, in `group_rules.permission_request_text`).
- Saturday mock-test time, date of the first examination, validation source (Phase 1 and later).

## Known limits
- A basic group that is converted to a supergroup gets a **new chat ID**. The old record would show as removed and the new one would register
  as a new group. Convert before adding the bot, or disconnect the old record.
- The join, removal and promotion handling runs inside the webhook request (a few Telegram calls). If it fails, Telegram retries the update; registration and the welcome claim are safe to repeat.
- **Check now** runs a live preflight in the web process, so the web process needs the bot token too (as in Phase 1).
- Group messages are still ignored by the learner bot (unchanged); analysis of them starts in Phase 4.

## Verified here / not verified
Verified: 35 new tests (stdlib only), including the real job engine with the gate, a removal and re-add, repeated updates, a lost
webhook update, a Telegram outage, and mutation checks (removing the welcome claim or the management check makes tests fail); the 27 + 53 + 36 Phase 0 and Phase 1 tests and the other pure suites unchanged; Python syntax of every changed file; template
block balance, CSRF and no-inline-style checks; migration-vs-model column match.
**Not run:** `tests/test_cm2_db.py`, the migration on Postgres, the dashboard in a browser, aiogram calls against Telegram, `ruff`.
First real run: `alembic upgrade head`, `pytest -q -m db tests/test_cm2_db.py`, `python -m bots.set_webhook`, then add the bot to a **test** group and watch Groups.
