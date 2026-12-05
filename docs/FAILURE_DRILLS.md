# Failure drills (staging)

The automatic drills (`tests/test_cm9_drills_pure.py`) prove the logic. These four prove the real machines. Run each on the staging server with a staging group, then record the result on the **Launch** page.
Before each: the Health Centre shows nothing blocked, no group is locked, and note the time.

## 1. Server stopped in the middle of a class (`class_kill`)
1. Start a class (Classroom page, Start now) and wait for the first question.
2. Kill the worker hard: `docker compose kill -s KILL worker` (not a clean stop).
3. Wait 2 minutes. Answer the open question in the group (Telegram holds it).
4. Start the worker: `docker compose up -d worker`.
5. Pass if within about 6 minutes: the class carries on from the same question, no message in the group is repeated, and at the end the group is opened again.
## 2. Server stopped while the group is locked (`lock_kill`)
1. Start a class, wait until the group is locked (members cannot write).
2. Kill the worker and the web container: `docker compose kill -s KILL worker web`.
3. Start both. Pass if the class resumes (the lock is kept), or, if you cancel the class on the Classroom page instead, the group is opened again by the next minute. Check in Telegram that members can write.
## 3. Server stopped in the middle of a mock test (`exam_kill`)
1. Open a mock test, start it as a learner, answer 3 questions.
2. Kill the worker and web. Wait 10 minutes. Start them.
3. Pass if the learner can carry on, the timer shows the lost minutes given back (a `test_timers_extended` alert appears), and when the window closes every learner receives one result and the group one summary.
## 4. Backup restore (`backup_restore`)
Restore the newest database backup into a scratch database, point a scratch copy of the dashboard at it, sign in, and open Overview, Audit and Health. Pass if they load with data from the last 24 hours.

If any drill fails: do not launch. Write what you saw in the note, fix it, and run it again.
