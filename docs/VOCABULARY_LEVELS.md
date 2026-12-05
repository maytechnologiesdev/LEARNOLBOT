# How vocabulary is structured by level (phase N3)

| Level | Name | Headword length (hard max) | Generator length mix | Definitions/examples |
|---|---|---|---|---|
| 1 | Beginner | 7 | 2-4 / 5 / 6-7 | sentences up to 10 words, no word over 8 letters |
| 2 | Elementary | 10 | 4-6 / 7-8 / 9-10 | up to 14 words, no word over 10 letters |
| 3 | Intermediate | 13 | 5-7 / 8-10 / 11-13 | up to 18 words, one longer word allowed |
| 4 | Upper-intermediate | 17 | 6-8 / 9-12 / 13-17 | up to 24 words, two longer words allowed |
| 5 | Advanced | **31** | 7-9 / 10-13 / 14-19 / **20-31** | up to 40 words, anything |

Rules, enforced in code (`app/vocabulary/level_policy.py`), not left to the AI:
1. A word longer than its level's maximum is rejected (a 20-letter word cannot be Level 3).
2. Synonyms, antonyms, related words, definitions, examples and notes must also fit the level, so a beginner card never carries an expert word.
3. A learner sees only PUBLISHED words at or below their own level AND their plan's cap (`learner_visible_filter`). An un-placed learner is treated as Level 1.
4. The admin's level and topic are authoritative; the model's own level field is ignored.

Why the AI no longer gets stuck on simple English: generation is planned by length bucket (Level 5 includes 20-31 letter words),
the model is told exactly how many words per bucket, every word is re-checked in code, short words cannot fill long slots,
and missing buckets are re-requested with specific feedback. A batch that cannot fill a bucket reports the shortfall
(`/jobs` shows filled/needed per length range; `/inventory` warns when Level 5 has no words over 20 letters).
