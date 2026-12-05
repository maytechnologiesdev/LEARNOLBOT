# Launch checklist (N7). The owner signs off at the bottom.

Tick a box only when you have **seen it work**, not when you believe it works.

## A. Things only you can do
- [ ] The bot created in BotFather (ONE bot); token in `.env`; `OWNER_TELEGRAM_USERNAME` set to the owner's exact @username; **the old tokens, if any were ever pasted anywhere, revoked**
- [ ] Domain bought, DNS pointing at the server, `DOMAIN` and `PUBLIC_BASE_URL` set (or Railway domain)
- [ ] `.env` complete (see `.env.example`); secrets generated with `backend/tools/generate_env_secrets.py`; none were pasted into chats or tickets (rotate any that were)
- [ ] `GEMINI_API_KEY` created and `GEMINI_MODEL_ID` verified against the real models list (decisions.md #15)
- [ ] Billing/quota on the Google project checked; daily caps set from the cost model (decisions.md #16)
- [ ] All items in `docs/decisions.md` answered
- [ ] Terms and Privacy text read, edited and approved; lawyer review done (decisions.md #8, #10, #13)
- [ ] Off-server backup location created (rclone remote) and the backup passphrase stored **away from the server**
- [ ] External uptime monitor on `/health`; heartbeat URL in `HEARTBEAT_PING_URL`

## B. Run on a real stack (the sandbox that built this had no PyPI access)
- [ ] `pip install -r backend/requirements-dev.txt`, then `cd backend && pytest -q` against a real Postgres (`TEST_DATABASE_URL_SYNC=...`): **all green**
- [ ] `alembic upgrade head && alembic downgrade base && alembic upgrade head` on an empty database: **passes**
- [ ] `ruff check . ../bots`: clean
- [ ] `docker compose -f docker-compose.prod.yml config` prints without errors; `up -d --build` brings every service healthy
- [ ] Both webhooks registered; `getWebhookInfo` shows no `last_error_message`
- [ ] Walk-through as a brand-new Telegram account: `/start` → placement → `/word` → `/quiz` (every quiz type appears over a few runs) → `/revision` → `/progress` → `/privacy` → `/terms`
- [ ] Walk-through of Pro: `/upgrade` → admin verifies a (real, small) payment → issues code → `/activate` → expiry shown in Lagos time → wrong code three times shows the lock → `/activate` again after the lock
- [ ] One bot: the owner account sends /start and is told it is the owner (once); `/admin` shows the menu; `bots.owner show` names that ID. A different Telegram account typing `/stats` or `/admin` gets only the ordinary "I did not understand" reply; your account can `/stats`, `/users`, `/broadcast` (preview then confirm), `/incidents`
- [ ] Rename the owner's @username in Telegram: the owner still has the admin menu. Message from another account that took the old username: no admin access and a `owner_username_used_by_another_account` log line
- [ ] If an old second (admin) bot existed: `python -m bots.set_webhook --retire-admin`, then revoke its token in BotFather and delete it from `.env`
- [ ] Force an error (staging only): the learner sees a friendly message, `/incidents` shows it with no stack trace, logs are redacted
- [ ] `/admin` website: log in, change the initial password, verify a test payment, check the audit log

## C. Content
- [ ] The seed words reviewed **by a person** (IPA, definitions, examples) and published. Count per level vs the plan's target (300 per level for 1-4, 150 for level 5): _____ / level. Use the admin generator to fill the rest, reviewing every word
- [ ] Inventory view shows no level below the low-stock threshold for the pilot length

## D. Security and privacy
- [ ] Database roles: runtime uses `learnol_app`, migrations use the owner (`scripts/db_roles.sql`)
- [ ] Only ports 22, 80, 443 open; SSH keys only; fail2ban on; automatic security updates on
- [ ] `https://DOMAIN` returns `Strict-Transport-Security`; `/health/deep` and `/internal/*` return 404 from outside
- [ ] CI green including the `security` job (secret scan, dependency audit)
- [ ] Mandatory security tests: a learner cannot reach admin endpoints; only the owner can use the admin commands; no stack trace reaches a learner; keys and codes never appear in logs (covered by the test suite; confirm they ran green in B)
- [ ] Privacy procedures read; you know how to export and delete one learner (`PRIVACY_PROCEDURES.md`); breach checklist printed or saved offline

## E. Backups and recovery
- [ ] `scripts/backup.sh` ran, the file is in the off-server location
- [ ] **Restore drill passed.** Date: ______  Time taken: ______ seconds  Run from the off-server copy: yes / no
- [ ] Rollback tried once on staging (`./scripts/deploy.sh rollback`)

## F. Pilot (20 to 50 real learners, two weeks)
- [ ] Words arrive at the learners' set times for 7 days in a row
- [ ] Revisions appear when due; scores and progress match what learners see
- [ ] Top issues from feedback fixed; no open critical or high incident
- [ ] AI cost per active Pro learner measured and inside your budget
- [ ] Heartbeat and uptime alerts tested by stopping the worker once

## Sign-off
Owner: ____________________  Date: ____________  Version/commit: ____________

## Channel module, Phase 1
- [ ] `alembic upgrade head` (0008) and `pytest -q -m db tests/test_cm1_db.py` pass
- [ ] The student bot (@maylearnolbot) is an admin of @MAYLEARNOLS with "Post messages" (one bot, one token)
- [ ] Your Telegram ID is `SUPER_ADMIN_TELEGRAM_ID` or in the cm admin list; `/channel` answers you and nobody else
- [ ] Channel timezone set; posting times checked (defaults 06:00 and 20:00)
- [ ] At least 3 approved words and 3 approved idioms; **Check now** shows "ready" for both
- [ ] **Publish now** on a test channel: all parts arrive in order, poll works, audio plays or is skipped with a warning
- [ ] Restart the worker mid-post once and confirm no message repeats and the post still finishes (a warning alert appears only if a message was in doubt)

## Channel module, Phase 2
- [ ] `alembic upgrade head` (0009) and `pytest -q -m db tests/test_cm2_db.py` pass
- [ ] `python -m bots.set_webhook` was run after deploying (the Alerts page shows no `webhook_missing_updates`)
- [ ] The existing group shows **Passing** on Groups within a few minutes; its timezone is set
- [ ] The approved welcome wording is saved on each group's page (the draft is replaced)
- [ ] Add the bot to a **test** group as an admin: it appears on Groups and exactly one welcome arrives; remove and re-add it: no second welcome
- [ ] Remove the bot's "delete messages" right: an alert, a short request in the group, the group page says Stopped; restore it: the alert resolves
- [ ] Remove the bot from the test group: a critical alert and Stopped; then **Disconnect** a group and confirm its waiting jobs show as cancelled

## Channel module, Phase 3
- [ ] `alembic upgrade head` (0010) and `pytest -q -m db tests/test_cm3_db.py` pass
- [ ] `python -m bots.set_webhook` was run again after deploying (the Alerts page shows no `webhook_missing_updates`; the webhook now includes `poll_answer`)
- [ ] In a **test** group (bot an admin, group Passing), start a test session from **Sessions** with two accounts: the opening, the first idea and a poll arrive; votes appear on the session page with response seconds
- [ ] Vote wrong with five or more accounts: a re-explanation and a different question follow, and after three loops the concept is flagged; vote with fewer than five: the message shows the count and nothing is repeated
- [ ] Restart the worker while a poll is open: the poll closes on time, the next idea follows, no message repeats
- [ ] **Pause** during a poll, wait past its window, **Resume**: the question is judged once; remove the bot's admin rights mid-session: the session pauses with an alert and **Resume** refuses until the group is Passing again
- [ ] The group never shows a learner's name next to an answer; the Overview shows a **Sessions** tile

## Channel module, Phase 4
- [ ] `alembic upgrade head` (0011) and `pytest -q -m db tests/test_cm4_db.py` pass
- [ ] Each group has its timezone, the bot has **Restrict members**, the group shows **Passing**, and **Classroom** lists at least three approved lessons (the Overview's **Lesson plans** tile is green)
- [ ] In a **test** group, press **Start class now**: the topic announcement arrives with topic, introduction, objectives, study time and start time; the class starts; the group closes (try to write as a member: refused) and the polls still work
- [ ] Let the class end: the final assessment is asked without teaching again, the group opens again with a message, and the permissions are exactly as before (check them in Telegram)
- [ ] During a class press **Unlock now** as a Moderator: the group opens within a minute and the class is paused; **Resume** closes it again
- [ ] Cancel a class mid-way: the group opens within about two minutes
- [ ] Restart the worker mid-class once: the class resumes, the group stays closed, nothing repeats
- [ ] Use a very short time limit on a test class so it ends unfinished: the **Classroom** page shows the carry-over; the next class announces and finishes it first and repeats nothing
- [ ] Write a message with a known mistake ("He don't like it") from two accounts in the test group, one that has started the bot: only that one gets a private correction (up to 3 a day); **Classroom** shows the category count and no names; the example appears only after it has been seen twice
- [ ] Remove all approved lessons: the next preflight and the morning step raise `class_no_content` and no empty class runs

## Channel module, Phase 5
- [ ] `alembic upgrade head` (0012) and `pytest -q -m db tests/test_cm5_db.py` pass
- [ ] Every approved lesson has a `practice` list (the lesson page shows no warning about the bank being smaller than the largest size-table band)
- [ ] In a **test** group, finish a class: within about two minutes the group shows **Get take-away assignment**; the post names the idea(s) it covers and says only learners who tap receive it
- [ ] From an account that has **never used the bot**, tap the button: Telegram shows **Start**; press it once: the introduction and question 1 arrive, with no second step
- [ ] From an account that is **not in the group** (use the link from a friend): the bot says it could not see you as a member and nothing is stored
- [ ] Answer by tapping and by typing; stop half-way, tap the button again: it welcomes you back at the same question; an old button does nothing
- [ ] **Assignments** shows who tapped, who it reached, progress and correct answers, and no learner is named in the group
- [ ] Press **Run the review now**: the group gets one review (counts, ideas to revise, the most-missed questions with why the common wrong answer is wrong), each submitter gets a private result with corrections, and **Passed to the topic selector** lists the weak ideas (needs at least 5 learners answering on an idea)
- [ ] Run the review again: no second group message, no second private result, the learners' statistics did not change
- [ ] Block the bot from one test account before the review: its result is marked **unreachable** and nothing else is affected
- [ ] Edit the size table, finish another class: the question count follows it; **Pause take-away assignments** stops the next one and the review
- [ ] Remove a lesson's practice bank and every spare class question: the next assignment is empty, no button is posted, and the Overview shows the amber **Take-away assignments** tile with the next step

## Channel module, Phase 6 (Sound of the Day)
- [ ] `alembic upgrade head` (0013) and `pytest -q -m db tests/test_cm6_db.py` pass (neither was run in the build sandbox)
- [ ] **Channel posts, Sounds tab**: create a sound with an exercise for every idea and at least 3 assessment questions; the page lists anything missing; an unfinished sound cannot be approved
- [ ] Attach audio (a Telegram file ID or a link) for the sound and some example words; **Preview** shows six parts and the audio count
- [ ] Two sounds with the same IPA cannot both be live; /θ/ and /ð/ can
- [ ] In the **test** channel, post the sound now: six parts two minutes apart, the sound plays in part 1, the example words play in part 3, a quiz poll closes the post, and the invitation to the group is in part 5
- [ ] In the **test** group, press **Start lesson now** on the Sounds page: one announcement, the explanation, the audio after the idea it belongs to, a poll after each idea, the final assessment, then the closing result with no names
- [ ] Break one audio link on purpose: the lesson carries on without it and the Overview shows a warning
- [ ] Rehearse a cut-off (low time limit on a test copy): the bot says it will carry on; **Sounds** lists the lesson with the section where it stopped; the next lesson starts with the rest and does not repeat a finished section
- [ ] **Continue lesson** teaches the rest alone; pressing it a second time while it runs changes nothing; **Drop** removes it from the waiting list but keeps the history
- [ ] **Pause the lesson** stops the next lesson but not the channel post; the channel's own Sound of the Day pause does the opposite; the chat-wide pause stops both
- [ ] With a class still running at lesson time the lesson waits, and after the catch-up window it is marked missed with an alert and is not started late
- [ ] Overview shows **Sound of the Day** runway and **Sound of the Day lessons** tiles

## Channel module, Phase 7 (mock tests and examinations)
- [ ] `alembic upgrade head` (0014) and `pytest -q -m db tests/test_cm7_db.py` pass (neither was run in the build sandbox)
- [ ] **Tests** page: set the mock test time and (for examinations) the first examination date for the real group; the Overview tile says nothing is missing
- [ ] In the **test** group, **Schedule a test by hand** a mock test for a few hours ahead: the questions are built, the preflight is green, **Start now** posts the button with the right link
- [ ] Tap the button from two accounts: the introduction and the first question arrive privately with the time left; answering by tapping and by typing both work; the group sees nothing
- [ ] Let one attempt run past its timer: it is handed in, the learner is told, the score appears (mock) and the rest counts as not answered
- [ ] **Stop**, then **Release results**: one summary with the leaderboard in the group, one private report for each learner, nothing sent twice if you press again
- [ ] A learner who has not started the bot taps the button: Telegram shows Start, then the first question arrives; a learner who blocked the bot is listed as not delivered
- [ ] **Reschedule** an announced test: the group is told the new time; **Extend**, **Cancel** and **Allow a retake** each work and are in the audit log
- [ ] **Pause tests** for the group: nothing is announced or opened; **Start now** still opens it
- [ ] Rehearse an examination with a hand-written set of at least 40 questions in sections; after its release the weak ideas are flagged and the next class topic reflects them
- [ ] The leaderboard shows only scores beside names (never a mistake); switch `test.leaderboard` to ranks and off and check both


## Channel module, Phase 8 (reports, leaderboards, analytics, retention)
- [ ] `alembic upgrade head` (0015) and `pytest -q -m db tests/test_cm8_db.py` pass (neither was run in the build sandbox)
- [ ] **Reports** page: the report time is set for the real group and the preflight shows no clash with the class; the leaderboard display and basis are what you want
- [ ] In the **test** group, **Build now** a complete past week: the run page shows the analytics, the leaderboard and the private reports; the group gets one review; each account gets one private report; pressing Build now again sends nothing twice
- [ ] A learner who never started the bot is listed as "never started the bot", not as an error; **Send the unsent private reports** works after they start it
- [ ] `/report` in the private chat shows the last 30 days; in a group it does nothing
- [ ] `/deletemydata` asks for confirmation; after "Yes" the request is in the **Data** page's deletion log, the learner's rows are gone from the run page, the learner is told once, the analytics are unchanged
- [ ] **Data** page: set a short retention period in the test group, **Run retention now**: old rows go, the periods are listed as "source removed", the run is in the list and in the audit log; set it back
- [ ] **Carry out every finished deletion again** runs and removes nothing that was created after each deletion
- [ ] Downloads: the analytics CSV has no learner in it; the learner reports and leaderboards CSV opens only for the Owner and Moderators; each download is in the audit log
- [ ] **Pause reports** for the group: nothing is built or sent; **Build now** still works. The Overview shows Reports and Retention tiles
- [ ] The privacy notice you publish matches `/privacy` (it now says group records are kept 12 months and can be deleted)

## D. Channel and group module (Phase 9)
These are tracked on the dashboard at `/admin/cm/launch/`, where the Owner signs each one. The page will not let an item the system can check be signed while its check says no.
- [ ] Migration `0016` applied (`alembic upgrade head`) before the new worker starts (the job table gains a column)
- [ ] The webhook is registered again if Phase 3 was not deployed before (`poll_answer`)
- [ ] Redis reachable from the worker (the Health Centre shows no `pacing_degraded`)
- [ ] The four failure drills of `docs/FAILURE_DRILLS.md` passed on staging and recorded
- [ ] The pilot week started on the Launch page and finished with no unresolved warning or critical alert
- [ ] Every chat has a time zone; the bot is an admin in the channel and every group; the mock test time, the first examination date and the report time are set
- [ ] At least 7 days of approved content for every daily activity
- [ ] The first lessons, words, idioms and sounds were read by a person
- [ ] The alert contacts (who is told, in what order) are written down
- [ ] All items on the Launch page are signed
