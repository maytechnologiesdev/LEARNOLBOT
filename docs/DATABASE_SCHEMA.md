# Database schema (N1 + N2)

N1: users (stub), admin_users, admin_roles, admin_permissions, admin_role_permissions, admin_audit_logs (append-only),
system_settings, setting_history, incidents, incident_events, incident_affected_users, system_logs, dead_letter_jobs.

N2 (migration 0002, explicit operations):
| Table | Purpose | Key points |
|---|---|---|
| users (extended) | Learner identity | `telegram_id` unique (numeric ID is the identity); `username_snapshot` (changeable); `status` active/suspended (CHECK); `is_reachable`, `unreachable_at` |
| user_profiles | Level | 1:1 with users (unique FK, cascade); `current_level` NULL until placement; `level_provisional` |
| user_settings | Preferences | 1:1; `timezone` (default Africa/Lagos), `delivery_time` (local, default 08:00), `daily_word_count` (>=1), `reminders_enabled` |
| level_history | Evidence for each level change | `old_level`, `new_level`, `provisional`, `source`, `evidence` JSONB (question ids, correctness, bank version) |

Short-lived state is in Redis, not Postgres: `placement:<telegram_id>` (1 h TTL), `tg:upd:student:<update_id>` (dedup),
`rl:*` (send rate limits), `lock:*`.

## N6 (migration 0006, plain SQL, run and verified on PostgreSQL 16)
| Table | Purpose | Key points |
|---|---|---|
| announcements | One admin broadcast | `segment` all/free/pro/level:N, `text`, `status` queued/sending/done/cancelled (CHECK), `recipients_total` (snapshot), `cursor_telegram_id` (keyset resume point), sent/unreachable/failed counters |
| notification_logs | Per-recipient result | unique `(announcement_id, telegram_id)` makes a retried batch exactly-once; `status` pending/sent/unreachable/failed; cascades with the announcement |
| incidents (+column) | | `last_alerted_at` de-duplicates Super Admin alerts (one atomic UPDATE) |

Alerts reuse `admin_notifications` (kinds `incident_alert`, `broadcast_done`). `system_logs` is now written (WARNING and above) by `DbLogHandler`.

## Channel and group module, Phase 0 (migration 0007)
| Table | Purpose | Notes |
|---|---|---|
| cm_chats | Registered channel and group | PK `chat_id`; `type` channel/group/supergroup; `status` active/inactive/removed/disconnected; `timezone` NULL = no schedule runs |
| cm_settings | Settings layers | unique `(scope, key, is_override)`; scope `global` or the chat id; overrides may expire; value is `{"v": ...}` |
| cm_updates_seen | Durable duplicate-update record | PK `(bot, update_id)`; `completed_at` NULL = still processing; purged after 7 days |
| cm_jobs | Keyed jobs | unique `idempotency_key` (`chat:date:step`); status pending/running/retry/done/dead/cancelled |
| cm_dead_jobs | Jobs that failed three retries | FK to `cm_jobs`; `rerun_at` set when an admin re-runs one |
| cm_admins | Owner / Editor / Moderator | linked by `telegram_id` or `web_username`; the Super Admin is the Owner without a row |
| cm_activity_log | Chat events | indexed by `(chat_id, at)` |
| cm_alerts | Alerts | repeats of one open `(type, chat_id)` are grouped (`occurrences`); severity info/warning/critical |
| cm_permission_backups | Permissions saved before a lock | partial unique index: one unrestored backup per chat |

The document's `audit_log` is the existing `admin_audit_logs` (actions prefixed `cm.`).

## Channel module, Phase 1 (migration 0008)
`cm_words`, `cm_idioms` (the banks; a partial unique index keeps one live item per normalised word/idiom), `cm_posts` (one per chat, activity and local day), `cm_post_parts` (one row per Telegram message, with its message ID), `cm_preflight_results` (last preflight per activity and date). Models in `database/models/cm_channel_models.py`.

## Channel module, Phase 2 (migration 0009)
`cm_group_settings` (one row per group: `active` management switch, `welcome_enabled`, `welcome_text`, `restriction_enabled`, and the gate state `ready` / `state` / `bot_status` / `missing` / `checked_at` / `request_key`, `added_by`). The group's timezone, schedule, threshold and assignment table are NOT here: they are `cm_chats.timezone` and the chat's rows in `cm_settings`. `cm_chats.welcome_sent` records that the welcome was claimed. Model in `database/models/cm_group_models.py`.

## Channel module, Phase 3 (migration 0010)
`cm_sessions` (a teaching session: `kind`, `status`, `day`, `plan`, `cursor`, `step_no`, `resumes`, `settings`, `current_section`, `current_question`, `is_test`, `carryover_from`), `cm_session_sections` (`position`, `mastery_rate`, `loops_used`), `cm_questions` (one row per question asked: `attempt_no`, `type`, `options`, `correct_answer`, `marking_rule`, `telegram_poll_id`, `status`, `responders`, `correct_count`, `skipped_count`), `cm_responses` (one per learner per question: `answer`, `correct_answer`, `is_correct`, `response_seconds`, `attempt_no`, `skipped`, `answered_at`; unique on question and learner), `cm_concept_stats` (per chat and normalised concept: `attempts`, `correct`, `flagged`), `cm_learner_stats` (per learner and chat: `answered`, `correct`, `accuracy`, `strengths`, `weaknesses`), `cm_session_messages` (the outbox: one row per message a session sends, `msg_key` unique). The document's `date` and `order` columns are `day` and `position`. Models in `database/models/cm_session_models.py`.

## Channel module, Phase 4 (migration 0011)
`cm_lesson_plans` (a lesson: `day`, `topic`, `intro`, `objectives`, `understand`, `estimated_minutes`, `sections`, `assessment`, `carryover_flag`, `status` draft/flagged/approved/scheduled/used/skipped, `flag_reason`, `priority`, `origin`, `model_id`, `validation`, `source_session_id`, `used_session_id`, approval fields), `cm_class_days` (one row per group per local day: `lesson_plan_id`, `carry_plan_id`, `session_id`, `weak_concepts`, `review_done_at`, `topic_announced_at`, `reminder_sent_at`, `closed_at`, `outcome`, `dropped`, `note`; unique on chat and day), `cm_mistake_log` (`day`, `category`, `anonymised_example`, `count`; **no learner column by design**), `cm_lock_state` (`session_id`, `backup_id`, `status` locking/locked/unlocked, `original_permissions` as a copy, `locked_at`, `unlocked_at`, `unlock_reason`; a partial unique index allows one open lock per chat; restoring reads `cm_permission_backups`), `cm_feedback_counts` (per chat, learner and day: how many private corrections were sent; counts only, purged after two days). The document's `date` is `day`. Models in `database/models/cm_class_models.py`.

## Channel module, Phase 5 (migration 0012)
`cm_assignments` (one per class session, unique on `session_id`: `chat_id`, `day`, `question_count` asked for by the size table, `generated_at`, `status` draft/open/reviewed/cancelled, `accuracy` of the class, `plan` (sizing, concept weights, shortfall, summary of unreached sections), `regenerated`, `button_posts`, `button_posted_at`, `closed_at`, `reviewed_at`, `review` (aggregate result), `weak_concepts`, `used_for_day`, `flag_reason`, `created_by`), `cm_assignment_questions` (`assignment_id`, `position`, `concept`, `type`, `text`, `options`, `correct_answer`, `marking_rule` option_text/exact/accepted/keywords, `accepted`, `explanation`, `wrong_notes`, `examples`, `source`), `cm_assignment_requests` (primary key assignment and learner: `username_snapshot`, `requested_at`, `delivered_at` NULL until the first question reached the learner, `attempts`, `last_error`), `cm_submissions` (unique per assignment and learner: `submitted_at`, `answered_count`, `correct_count`, `incorrect_count`, `skipped_count`, `cursor`, `status` in_progress/submitted/reviewed, `result_status` ''/sending/sent/unconfirmed/unreachable, `result_sent_at`, `stats_recorded_at`), `cm_submission_answers` (primary key submission and question: `answer`, `is_correct`, `skipped`, `answered_at`). The document's `assignments`, `assignment_questions`, `assignment_requests`, `submissions` and `submission_answers` carry the `cm_` prefix. New column: `cm_lesson_plans.practice` (the lesson's take-away question bank). Models in `database/models/cm_assign_models.py`.

### Channel module, Phase 6 (migration 0013)
`cm_sounds` (the Sound of the Day bank: `name`, `norm_key` the IPA without slashes, `ipa`, `kind` vowel/consonant, `voicing`, `production`, `tongue`, `lips`, `teeth`, `airflow`, `example_words_by_position` JSON {initial, medial, final}, `confusable_sounds`, `differences`, `common_errors`, `exercises` JSON [{concept, title, instructions, questions}], `assessment_questions` JSON, `audio_file_ids` JSON {sound, <word>}, `status` draft/flagged/approved/scheduled/published/skipped, `flag_reason`, `scheduled_for`, `published_at`, plus `validation`, `origin`, `model_id`, `created_by`, `approved_by/at` as for words and idioms; one live row per `norm_key`), `cm_sound_progress` (the document's `sound_progress`; unique on `session_id`: `chat_id`, `sound_id`, `completed_sections`, `stopped_at_section` (1-based, NULL when finished), `stopped_at_concept`, `remaining` JSON {topic, title, sections} still to teach, `continuations` times already carried, `status` pending/continued/finished/dropped/cancelled, `continued_in_session_id`), `cm_sound_days` (one per group and local day, unique on `chat_id, day`: `sound_id`, `carry_progress_id`, `session_id`, `announced_at`, `closed_at`, `outcome` ''/done/unfinished/cancelled/missed/skipped, `note`). The document's `sounds` and `sound_progress` carry the `cm_` prefix. Two constraints widened: `cm_posts.content_type` also allows `sound`, `cm_session_messages.kind` also allows `audio`. Models in `database/models/cm_sound_models.py`.

### Channel module, Phase 7 (migration 0014)
`cm_tests` (the document's `tests`: `kind` mock/exam, `chat_id`, `scheduled_for` the opening instant, `duration_minutes` the timer of one attempt, `pass_mark`, `status` planned/draft/ready/open/closed/released/cancelled/missed, `window_closes_at`; added: `local_date`, `revision`, `question_count`, `origin`, `allow_retake`, `retake_learners`, `plan`, `results`, `weak_concepts`, `weak_used_for_day`, `flag_reason`, `opened_at`, `closed_at`, `released_at`; one live test per chat, kind and day: a partial unique index that ignores cancelled tests), `cm_test_questions` (`test_id`, `section`, `concept`, `type`, `text`, `options`, `correct_answer`, `marking_rule`; added: `position`, `accepted`, `explanation`, `wrong_notes`, `examples`, `source`, `week`), `cm_test_attempts` (`test_id`, `learner_id`, `started_at`, `submitted_at`, `score`, `section_scores`, `status`; added: `attempt_no`, `username_snapshot`, `deadline_at` the timer, `cursor`, counts, `concept_scores`, `passed`, `seconds_taken`, `notice_status`, `result_status`, `stats_recorded_at`), `cm_test_answers` (one row per answered or skipped question), `cm_test_requests` (who tapped, and whether the first question reached them) and `cm_test_messages` (the group's outbox, claimed before it is sent and never sent twice).


### Channel module, Phase 8 (migration 0015)
`cm_report_runs` (one run of a group, kind (week/month) and period: `period_key` like 2026-W47 or 2026-11, `period_start`, `period_end`, `due_at`, `status` planned/built/posted/late/failed/cancelled, `revision`, `origin`, `participants`, `reports`, `built_at`, `posted_at`; unique on group, kind and period), `cm_report_messages` (the group's outbox for a run, claimed before it is sent and never sent twice), `cm_reports` (the document's `reports`: `learner_id`, `chat_id`, `period`, `accuracy`, `strengths`, `weaknesses`, `generated_at`; added: `run_id`, `period_key`, `period_start`, `period_end`, `answered`, `correct`, `username_snapshot`, `record` (by source, by concept, history, trend), `status` of the private send, `sent_at`; unique per group, learner and period), `cm_leaderboards` (the document's `leaderboards`: `chat_id`, `period`, `learner_id`, `score`, `rank`; added: `period_key`, `period_end`, `answered`, `correct`, `accuracy`, `username_snapshot`, `computed_at`), `cm_group_analytics` (counts, concepts, questions and days for a period in `data`; **no learner column**; `source_purged_at` says retention removed the learners' rows behind it), `cm_retention_runs` (each run: kind, actor, status, `detail` with what was removed per group) and `cm_deletion_requests` (the deletion log: `learner_id`, optional `chat_id`, `source` learner/admin, `status`, `counts`, `notice_status`).
