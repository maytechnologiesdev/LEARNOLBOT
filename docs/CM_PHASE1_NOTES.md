# Channel and group module, Phase 1 (channel: Word of the Day and Idiom of the Day)

Autonomous posting of one Word of the Day (06:00) and one Idiom of the Day (20:00) to @MAYLEARNOLS, in staged parts,
with content validation, repetition blocking, a preflight an hour before, and a dashboard to run all of it.

## Set up in this order
1. Deploy. `alembic upgrade head` (migration `0008`, five new tables, nothing in the Phase 0 tables changes).
2. Make the student bot (@maylearnolbot) an **admin of the channel with "Post messages"**. The preflight will tell you if it is not.
   There is **one bot and one token**: the student bot posts to the channel and takes the admin commands. No second token.
3. Set the channel's **timezone** (Overview page). With none, no schedule runs.
4. Add content: **Channel posts > Generate a draft** (Gemini) or **Add by hand**. Open each draft, read the flags,
   fix, then **Approve** (you say what you checked it against). Nothing posts until an item is approved.
5. Keep at least 3 approved items ahead for each activity (the Overview turns amber below 3 and red at 0).

## What was built (against the Phase 1 list)
| Requirement | Where |
|---|---|
| Word and idiom tables (`cm_words`, `cm_idioms`, `cm_post_parts`) | `database/models/cm_channel_models.py`, migration `0008` |
| Fields, statuses draft / flagged / approved / scheduled / published / skipped | same; rules in `cm/channel_content.py` |
| Word = 6 parts, idiom = 5 parts, gap 2 min, split at paragraph boundaries | `cm/channel_posts.py` |
| Audio in part 1, absent audio = post goes out without it + warning | `channel_posts`, `channel_flow._send_piece`, preflight `audio` check |
| Validation, flagged items wait for an admin | `channel_content.check_*` and `decide`, `channel_store._revalidate / approve_item` |
| Repetition blocked (180 days), checked at selection and at publish | `channel_rules.repetition_check`, `channel_flow.choose_item` (called by `schedule_item`, the preflight and `run_start`) |
| Default schedule runs when none is set; editable posting time | `schedule.channel.*` settings (Phase 0), `set_posting_time` |
| Preflight 60 min before, per activity | `channel_flow.preflight`, `channel_rules.evaluate`, table `cm_preflight_results` |
| Pause/resume, skip, schedule, publish now, stop, retry | `channel_store`, Channel page and item/post pages |
| Preview of every part with its delay | item page ("Preview: exactly what will be sent") |
| History of published items, each publish in the activity log and audit log | `/admin/cm/channel/history`, `/post/{id}`; events `post.*`; audit `cm.post.*`, `cm.channel.*` |
| Repetition check tool | Channel page, bottom |
| Upcoming schedule (ready / at risk / blocked with reasons) | Channel page, "Upcoming posts" |

## How a post runs
`cm.run_due_jobs` (every minute) first calls the **planner**, which queues for today and tomorrow, per activity:
`{chat}:{date}:word.pre` (post time minus the preflight lead, 60 min) and `{chat}:{date}:word.start` (post time).
The start job checks pause, the catch-up window and the bot's live rights, picks the item, **re-checks it and the
repetition rule**, freezes the text of every part into `cm_post_parts`, sends part 1, and queues part 2. Each part job
sends its piece(s) and queues the next, so a part in back-off can never be overtaken. A piece is marked `sending` before
the Telegram call and `sent` (with its message ID) right after.

## Decisions I made (change any of them)
1. **No validation source is configured.** The build document lists "source for definitions, IPA and audio" as open, so I did
   not pick one. Content is checked locally (complete, Telegram limits, IPA looks like IPA, examples use the word,
   British spelling, forms present for the class of word, poll valid). With no source, **every item ends up `flagged`
   ("not verified") and an admin approves it**, saying what they checked it against; that is recorded. Adding a source later
   is one function: `channel_store.source_verdict`. Content that is incomplete cannot be approved at all.
2. **Parts are one Telegram message each, so "2 minutes apart" is 1 to 3 minutes in practice.** The worker runs once a minute.
   Each part is timed from the start of the post (no drift) and never sooner than the gap after the previous one.
   The pieces of one long part go out back-to-back (1 s apart), not 2 minutes apart.
3. **At most one post per activity per local day** (database-enforced). `Publish now` therefore refuses if today's has started.
4. **A late post is skipped, not posted at a silly hour.** `channel.post_catchup_minutes` (default 180): beyond it the post is
   dropped with a critical alert, and the item stays approved for the next day.
5. **A post that has sent part 1 counts as used** (item becomes `published`, so the repetition clock starts) even if later parts fail.
   Open the post's page and **Retry**; **Stop** cancels the remaining parts.
6. **A message is never sent twice; the continuation always goes out.** Every Telegram message (each piece of a long part, each part)
   has its own row and idempotency key, `{chat}:{date}:{kind}.p{part}.{piece}`, and is *claimed* (pending to sending, one atomic update)
   before it is sent, then marked sent with its message ID. If the bot loses track (a crash or restart after the send began), the
   message is found still "sending". It is **not** sent again: it is marked *unconfirmed* (treated as delivered), a warning alert
   says so, and the post carries on with the rest of that long message and every later part. Only a message Telegram certainly did
   not take (refused, rate-limited, could not connect) is tried again, so the server being down never leaves a message in doubt.
   Telegram has no idempotency key of its own, so this tracking is ours; the one thing it cannot know is whether a message in doubt
   really reached the channel. The post's page shows it with **It arrived** and **Send it again**.
7. **Editing an approved item sends it back for approval.** A published item cannot be edited.
8. **Pause**: Owner, Editor and Moderator may pause or resume (`channel.pause`); pausing writes an override, resuming removes it, so it
   can never hide a pause set higher up. Pause stops new posts; a post in progress finishes unless stopped.
9. **Columns and tables beyond the document**: `cm_posts` (so a word can be posted again after 180 days without old parts in the way,
   and history has a row), `cm_preflight_results`; on words `quick_poll` (part 6 needs it), `norm_key`, `validation`, `origin`,
   `model_id`, `created_by`, `approved_by/at`; on parts `post_id`, `piece_no`, `kind`, `payload`, `sent_at`, `error`.
   `scheduled_for` is a **date** (the time of day comes from the posting-time setting).
10. **`spelling` is the word spelled out letter by letter** (filled in automatically if empty); pronunciation is the IPA plus the audio.
11. **Audio** is a Telegram file ID or an https link to an mp3. After the first successful send, Telegram's own file ID replaces the link.
12. **The poll is a quiz poll**, anonymous (a channel cannot have non-anonymous polls).
13. New settings: `channel.word_of_day.paused`, `channel.idiom_of_day.paused`, `channel.post_catchup_minutes` (180),
    `channel.runway_warning_days` (3). New roles rights: `channel.publish` (Owner, Editor), `channel.pause` (all three).
14. The AI prompt contains only the word/idiom, an optional hint and a list of recent words to avoid. No learner data.
15. A dead channel job raises the engine's usual **warning**; a post that stops part-way also raises a **critical** `*_post_failed`.

## Admin commands in the student bot
Admins are recognised by Telegram ID (the cm admin list and `SUPER_ADMIN_TELEGRAM_ID`), as elsewhere in the bot. A learner who types
`/channel` gets the normal unknown-command reply. Roles and audit entries are the dashboard's.

`/channel` (state) | `queue [word|idiom]` | `pause|resume [all|word|idiom]` | `publish word|idiom [id]` | `stop word|idiom` |
`retry word|idiom` | `approve word|idiom id what you checked it against` | `skip word|idiom id` | `help`.
The command is not in the public command menu. While `maintenance_mode` is on the student middleware answers every private message
with the maintenance notice, so use the dashboard then.

## How the posts read
Headings and labels are bold; the IPA, examples and similar idioms are italic; the word, its forms or the idiom is picked out in bold
inside each example. Text is tidied when it is saved (so the preview shows what is sent): a capital first letter and a full stop on
sentences, curly quotes and apostrophes, spaced en dashes, a real ellipsis, no space before punctuation and one after it, British
placement of the full stop after a closing quote. Words, IPA and word forms are left exactly as typed. The poll is plain text (Telegram
allows no formatting there) but is tidied the same way. An irregular form of an idiom ("broke the ice") is not picked out in bold.

## Known limits
- Telegram message length is counted with tags included, which over-counts, so splitting is slightly early, never late.
- The preflight's webhook check reads Telegram's last error; a bot on polling (dev) shows "n/a".
- Sound of the Day is Phase 6; its slot (13:00) is only used here to detect a clash with it.
- `Check now` runs the live preflight in the web process; it needs the bot token there too.

## Verified here / not verified
Verified: 53 + 36 new tests (stdlib only; the flow tests drive the real job engine minute by minute, including retries, a dead job,
and the crash points: after the Telegram call, after part 1, between pieces of a long message, between a part and the next job), the 27 Phase 0 tests unchanged, Python syntax of every file, the migration's SQL on SQLite (dialect
translated: syntax, constraints, the partial unique index), template CSP/CSRF static checks, migration-vs-model column match.
**Not run:** `tests/test_cm1_db.py`, the migration on Postgres, the dashboard in a browser, aiogram calls against Telegram,
Gemini, `ruff`. First real run: `alembic upgrade head`, `pytest -q -m db`, then add one word, **Check now**, **Publish now**
on a test channel before trusting the schedule.

## Still open from the document (do not guess)
Validation source for definitions, IPA and audio; Saturday mock-test time; per-chat timezone; welcome and warning wording.
