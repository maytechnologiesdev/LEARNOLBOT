# Channel and group module, Phase 6 (Sound of the Day)

One sound a day, taught twice from the same record: in the **channel** as a staged post of six parts with audio, and in the **group** as an
interactive lesson (explanation, audio, practice questions in polls, a final assessment). A lesson that is cut off after three hours is finished,
from the exact section where it stopped, at the start of the next one.

## Set up in this order
1. Deploy. `alembic upgrade head` (migration `0013`: three new tables, `cm_sounds`, `cm_sound_progress`, `cm_sound_days`, and two widened check
   constraints, a post may now be of kind `sound` and a session message may now be `audio`; nothing existing is renamed or removed).
   **No webhook change is needed.**
2. Open **Channel posts**, tab **Sounds**. Add a sound with **New** (or **Generate** and edit the draft). Every sound needs: name, British IPA, kind,
   voicing (consonants), how it is made, at least 3 example words, **exercises** (at least one question for each idea the lesson teaches) and at
   least 3 **assessment questions**. The page tells you what is missing. Approve it only after checking it against a pronunciation guide.
3. Add the **audio**: one line per file in the Audio box (`sound: <Telegram file ID or https link>`, `think: <...>`). The word before the colon is matched to
   the example words. Without audio the post and the lesson go out without it (a warning, not a block).
4. Check **Settings**: the Sound of the Day time is the existing `schedule.channel.sound_of_day` (13:00). The group lesson opens `sound.lesson_delay_minutes`
   (15) after it. The channel Overview now has a **Sound of the Day** runway tile like the word and the idiom.
5. Do one full run in the **test** group: press **Start lesson now** on the **Sounds** page, answer from two accounts, and check the audio, the polls
   and the assessment. To rehearse a cut-off, set the group's lesson time limit low on a test copy (the 180-minute cap is `sound_lesson_cap_minutes`).

## What happens each day (default times, Lagos)
| Time | What | Where it is decided |
|---|---|---|
| 12:00 | Preflight of the channel post (as for the word and the idiom) | Phase 1 |
| 13:00 | The channel post: six parts, two minutes apart | Phase 1 pipeline, `sound_posts.py` |
| 12:15 | Preflight of the group lesson (bot rights, webhook, a teachable sound, audio, group free) | `sound_flow.preflight` |
| 13:15 | The lesson is announced and begins; a lesson cut off yesterday comes first | `sound_flow.run_open` |
| up to 16:15 | The lesson (Phase 3 engine). Never more than three hours | `sound_lesson_cap_minutes` |
| each minute | The reconciler closes a finished lesson and saves where it stopped | `sound_flow.reconcile` |

The six channel parts: 1 the sound, its IPA, kind and audio; 2 how it is made; 3 words with the sound (each with its audio); 4 telling it apart;
5 common errors, things to practise and the invitation to the group; 6 a quick poll (the first assessment question).

## The Sounds page (Overview, "Sounds")
Per group: switch/pause state, the waiting (unfinished) lessons with where each stopped, and the recent lessons with outcome, where they stopped,
and counts of questions, answers and the correct rate (no names). Controls (Owner and Moderator only): **Pause or resume the lesson**, **Start lesson now**
(today's channel sound or any approved, scheduled or published one), **Continue lesson** (the rest alone), **Continue, then today's sound**, **Drop**.
Adding, editing, checking, approving, scheduling, generating and previewing sounds is the existing Channel posts page. Every action is audited.

## Decisions made while building (please confirm or change)
1. **A sound is a third kind in the Phase 1 pipeline, not a parallel one.** It gets the planner, preflight, repetition rule, staged parts, pause switches and
   history for free, and the old `SOUND_SLOT` placeholder became a real activity. This changed three Phase 1 and 5 tests that counted two activities
   (12 planned jobs not 8; a chat-wide pause skips 3 posts not 2; the migration head is `0013`).
2. **The six channel parts** are as listed above. Part 6 is the first assessment question as a quiz poll, so no separate quick-poll field is needed.
3. **A sound is identified by its IPA**, so /θ/ and /ð/ are different sounds and slashes or spaces do not matter. The 180-day repetition rule applies.
4. **The lesson teaches four ideas**: how the sound is made, words with the sound, telling it apart, common errors. An idea with nothing to teach (no
   confusable sounds, no common errors) is left out rather than invented. Each idea's questions come from the `exercises` list (tagged with the idea),
   and the final assessment from `assessment_questions`. Re-teaching text is built from the same record (slower, then by contrast, then a practice tip).
5. **Concept names carry the IPA** ("/θ/ how it is made") so the engine's per-concept statistics never mix two sounds.
6. **The lesson is built with the Phase 4 rules**: `to_lesson` produces a lesson that `class_rules.validate_lesson` accepts and the audio is attached
   to each idea after validation. Everything an admin types is escaped before it reaches the group.
7. **Audio in the group** is a new tracked message kind in the Phase 3 outbox (never sent twice, same as text and polls). Audio that Telegram refuses
   (a dead link, a wrong file ID) never stops the lesson: it carries on without it and raises a warning.
8. **The lesson runs in the group**, opening `sound.lesson_delay_minutes` (15) after the channel post so the post can be read first. It follows the
   channel's Sound of the Day time; there is no separate time for the group.
9. **The lesson teaches the sound the channel posted that day.** If the post has not started yet it waits (retries for about 12 minutes); if nothing was
   posted it is skipped with a warning. An admin's Start lesson now can teach any approved, scheduled or published sound.
10. **Three hours at most** is the existing Phase 3 setting (`sound_lesson_cap_minutes`, 180). It ends earlier when every idea and the assessment are done.
11. **Cut off at the limit:** the engine tells the group it will carry on (Phase 3), and `sound_progress` records the section where it stopped, how many
    sections were finished and exactly what is left (the idea in progress and everything after it). Completed sections are never in it.
12. **The next lesson carries the rest first, then the new sound, in one session** (as the class does). The carried time counts toward the three hours.
13. **A lesson is carried automatically at most twice** (`sound.max_continuations`). After that it waits for an admin (**Continue lesson**) so one long
    lesson cannot swallow every future lesson. A lesson cancelled before anything was taught hands the carried lesson back to the queue.
14. **Continue lesson** teaches the rest on its own (or, with the second button, the rest then today's sound). A manual start never carries by itself.
15. **No automatic lock** of the group during the lesson (`sound.lock` is off); it can be switched on and only works when the group's lock is on.
16. **No take-away assignment** after a sound lesson (Phase 5 is for classes). Sound lessons are not in the class topic selector either.
17. **A group that is busy** (a class still running) delays the lesson (retries about 12 minutes), then it is marked missed with an alert if the catch-up
    window (`sound.start_catchup_minutes`, 60) has gone. A missed lesson is never started late by itself.
18. **The AI helper never writes audio.** Audio file IDs are entered by an editor. When the bot first sends an audio from a link, Telegram's own file
    ID replaces the link, as for the Word of the Day.
19. **Pausing**: the channel post has its own pause on the Channel posts page; the group lesson has its own pause here; the existing chat-wide pause stops both.
20. **Pronunciation is British (RP)** in the AI prompt and the checks flag American spellings. A sound's IPA is checked for obviously wrong characters
    only. Nothing can check that the description of how a sound is made is right, which is why approval records what you checked it against.

## Questions for the owner
1. **Where do the audio files come from?** Telegram file IDs from the bot or https links to recordings. Nothing in this phase records or generates audio.
2. **Is 15 minutes after the channel post the right start for the lesson?** It is one setting (`sound.lesson_delay_minutes`) per group.
3. **Should a cut-off lesson be finished before today's sound (built) or only when an admin chooses?** Switch off `sound.auto_continue` for the second.
4. **Should the lesson lock the group like the class does?** Built off; `sound.lock`.

## What was tested, and what was not
- `tests/test_cm6_pure.py` (41 tests, standard library only): the content checks, the lesson build, the six parts and audio, the rules, and the whole lesson run
  through the real job engine and the real Phase 3 session engine against fakes: a full lesson with audio and an assessment, audio refused, a lesson cut
  off at its limit, the next lesson carrying the rest first without repeating a completed section, a manual continue, the carry limit, cancel handing the
  carried lesson back, missed, no sound, paused, group busy, the planner and the preflight. Also a sound published through the real Phase 1 pipeline.
- Phases 0 to 5 still pass (three assertions were updated, see decision 1).
- `tests/test_cm6_db.py` (11 tests) is written but **has not been run**: there is no PostgreSQL or SQLAlchemy in the build sandbox. Run
  `pytest -m db tests/test_cm6_db.py` and `alembic upgrade head` on a copy of your database before relying on `sound_store.py` and migration `0013`.
  Nothing was run against real Telegram either (audio upload, the audio of a lesson, the webhook).
- The dashboard templates were rendered only with a stand-in context; open the Sounds page and the Sounds tab once after deploy.
