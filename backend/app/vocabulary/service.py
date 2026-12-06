"""VocabularyService: all vocabulary business logic on a SYNC Session (A1, A6).

Bots (async) call it through `await session.run_sync(lambda s: VocabularyService(s).method(...))`; Celery tasks
call it directly. It knows nothing about Telegram, aiogram or Celery.
"""
from __future__ import annotations

import math
import re
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.administration.audit import audit
from app.core.errors import ValidationFailure
from app.core.settings_service import SettingsService
from app.database.base import utcnow
from app.database.models import (VocabularyGenerationJob, VocabularyReview, Word, WordAntonym, WordCategory,
                                 WordExample, WordPronunciation, WordRelated, WordSense, WordStatusHistory, WordSynonym)
from app.vocabulary import state_machine as sm
from app.vocabulary.difficulty import get_frequency_provider
from app.vocabulary.draft import SenseDraft, WordDraft
from app.vocabulary.duplicates import DuplicateIndex, normalize
from app.vocabulary.generation import (GenerationEngine, GenerationRequest, Slot, next_batch, plan_slots,
                                       sanitize_extras, validate_request)
from app.vocabulary.importer import ImportReport
from app.vocabulary.language import slugify
from app.vocabulary.lemma import lemmatize
from app.vocabulary.level_policy import effective_max_lengths, learner_ceiling
from app.vocabulary.validators import CheckReport, check_word

DEFAULT_TOPICS = (
    "Everyday Life", "Family and Friends", "Food and Drink", "Home", "Health and Body", "Travel", "Education",
    "Work and Business", "Money and Economics", "Technology", "Science", "Nature and Environment", "Weather",
    "Emotions and Feelings", "Character and Personality", "Society and Law", "Politics and Government",
    "Arts and Culture", "Sports and Leisure", "Communication", "Time and Number", "Medicine", "Philosophy",
    "Language and Literature",
)
EDITABLE_FIELDS = ("headword", "level", "topic", "definition", "example", "synonyms", "antonyms", "related",
                   "ipa", "etymology", "usage_note", "common_mistakes")
_ACTION_FOR = {sm.APPROVED: "approve", sm.REJECTED: "reject", sm.PUBLISHED: "publish", sm.ARCHIVED: "archive",
               sm.PENDING: "to_pending", sm.DRAFT: "to_draft"}


@dataclass
class StepOutcome:
    more: bool                    # enqueue another batch
    batch: int                    # the batch number to enqueue next
    failed: Exception | None = None   # terminal failure that must raise an incident


class VocabularyService:
    def __init__(self, session: Session, *, freq: Any = "auto"):
        self.session = session
        self.settings = SettingsService(session)
        self.freq = get_frequency_provider() if freq == "auto" else freq

    # ------------------------------------------------------------ settings / lookups
    def length_overrides(self) -> dict:
        return self.settings.get("vocab_level_max_length")

    def category(self, topic: str, *, create: bool = True) -> WordCategory | None:
        slug = slugify(topic)
        cat = self.session.scalar(select(WordCategory).where(WordCategory.slug == slug))
        if cat is None and create:
            cat = WordCategory(slug=slug, name=topic.strip()[:60])
            self.session.add(cat)
            self.session.flush()
        return cat

    def seed_categories(self) -> int:
        added = 0
        for name in DEFAULT_TOPICS:
            if self.category(name, create=False) is None:
                self.category(name)
                added += 1
        return added

    def load_index(self, exclude_id: uuid.UUID | None = None) -> DuplicateIndex:
        stmt = select(Word.headword, Word.id).where(Word.status.in_(sm.LIVE_STATES))
        if exclude_id is not None:
            stmt = stmt.where(Word.id != exclude_id)
        return DuplicateIndex([(h, str(i)) for h, i in self.session.execute(stmt)])

    # ------------------------------------------------------------ create
    def create_word(self, draft: WordDraft, level: int, *, source: str, actor: str,
                    initial_status: str = sm.DRAFT, index: DuplicateIndex | None = None,
                    job_id: uuid.UUID | None = None, report: CheckReport | None = None) -> Word:
        """Validate, then insert a word with all children in ONE savepoint (all or nothing)."""
        if initial_status not in (sm.DRAFT, sm.PENDING):
            raise ValidationFailure("New words start as draft or pending approval.")
        index = index if index is not None else self.load_index()
        fuzzy_error = bool(self.settings.get("vocab_fuzzy_duplicate_is_error"))
        report = report or check_word(draft, level, index=index, freq=self.freq,
                                      length_overrides=self.length_overrides(), fuzzy_is_error=fuzzy_error)
        if not report.ok:
            raise ValidationFailure("This word failed the automatic checks:\n- " + "\n- ".join(report.errors[:6]))
        category = self.category(draft.topic) if draft.topic else None
        word = Word(
            headword=draft.headword, word_norm=normalize(draft.headword), lemma_norm=lemmatize(draft.headword),
            word_length=report.length, level=level, category_id=category.id if category else None,
            part_of_speech=draft.part_of_speech, status=sm.DRAFT, source=source,
            etymology=draft.etymology, common_mistakes=draft.common_mistakes, usage_note=draft.usage_note,
            difficulty_score=report.difficulty_score, frequency_zipf=report.zipf,
            review_flags=report.warnings or None, generation_job_id=job_id, created_by=actor,
        )
        self._apply_children(word, draft)
        try:
            with self.session.begin_nested():
                self.session.add(word)
                self.session.flush()
        except IntegrityError:
            raise ValidationFailure(f"'{draft.headword}' already exists.") from None
        self._history(word, None, sm.DRAFT, actor, f"created ({source})")
        if initial_status == sm.PENDING:
            word.status = sm.PENDING
            self._history(word, sm.DRAFT, sm.PENDING, actor, "submitted for review")
        index.add(draft.headword, str(word.id))
        audit(self.session, actor, "vocabulary.create", f"word:{word.id}", None,
              {"headword": word.headword, "level": level, "source": source, "status": word.status})
        self.session.flush()
        return word

    @staticmethod
    def _apply_children(word: Word, draft: WordDraft) -> None:
        word.senses = [WordSense(position=i, pos=s.pos, definition=s.definition,
                                 examples=[WordExample(position=j, sentence=e) for j, e in enumerate(s.examples, 1)])
                       for i, s in enumerate(draft.senses, 1)]
        word.synonyms = [WordSynonym(position=i, term=t) for i, t in enumerate(draft.synonyms, 1)]
        word.antonyms = [WordAntonym(position=i, term=t) for i, t in enumerate(draft.antonyms, 1)]
        word.related = [WordRelated(position=i, term=t) for i, t in enumerate(draft.related, 1)]
        word.pronunciation = WordPronunciation(ipa=draft.ipa, syllables=draft.syllables)

    @staticmethod
    def to_draft(word: Word) -> WordDraft:
        return WordDraft(
            headword=word.headword, level=word.level, topic=word.category.name if word.category else "",
            senses=[SenseDraft(s.pos, s.definition, [e.sentence for e in s.examples]) for s in word.senses],
            synonyms=[t.term for t in word.synonyms], antonyms=[t.term for t in word.antonyms],
            related=[t.term for t in word.related],
            ipa=word.pronunciation.ipa if word.pronunciation else "",
            syllables=word.pronunciation.syllables if word.pronunciation else "",
            etymology=word.etymology, common_mistakes=word.common_mistakes, usage_note=word.usage_note)

    # ------------------------------------------------------------ transitions / review
    def get(self, word_id: uuid.UUID, *, lock: bool = False) -> Word:
        stmt = select(Word).where(Word.id == word_id)
        if lock:
            stmt = stmt.with_for_update(of=Word)   # category is eager-joined (LEFT OUTER JOIN): Postgres refuses FOR UPDATE on its nullable side
        word = self.session.scalar(stmt)
        if word is None:
            raise ValidationFailure("That word no longer exists.")
        return word

    def transition(self, word_id: uuid.UUID, target: str, actor: str, reason: str = "") -> Word:
        word = self.get(word_id, lock=True)
        current = word.status
        reason = sm.check_transition(current, target, reason)
        if target == sm.PUBLISHED:                       # publish gate: re-validate against today's rules
            self._publish_gate(word)
            word.published_at = utcnow()
        if current == sm.PUBLISHED and target != sm.PUBLISHED:
            word.published_at = None
        if target in (sm.DRAFT, sm.PENDING) and current in (sm.REJECTED, sm.ARCHIVED):
            self._ensure_headword_free(word)             # re-opening must not collide with a newer live word
        word.status = target
        self._history(word, current, target, actor, reason)
        self.session.add(VocabularyReview(word_id=word.id, reviewer=actor, action=_ACTION_FOR.get(target, target),
                                          reason=reason))
        audit(self.session, actor, "vocabulary.transition", f"word:{word.id}", {"status": current}, {"status": target})
        self.session.flush()
        return word

    def _publish_gate(self, word: Word) -> None:
        report = check_word(self.to_draft(word), word.level, index=self.load_index(exclude_id=word.id),
                            freq=self.freq, length_overrides=self.length_overrides(), fuzzy_is_error=False)
        if not report.ok:
            raise ValidationFailure("Cannot publish: " + "; ".join(report.errors[:4]))
        if word.category_id is None:
            raise ValidationFailure("Cannot publish a word without a topic.")

    def _ensure_headword_free(self, word: Word) -> None:
        clash = self.session.scalar(select(Word.id).where(
            Word.word_norm == word.word_norm, Word.id != word.id, Word.status.notin_((sm.REJECTED, sm.ARCHIVED))))
        if clash is not None:
            raise ValidationFailure(f"Another live word '{word.headword}' exists now, so this one cannot be reopened.")

    def edit_word(self, word_id: uuid.UUID, actor: str, **changes: Any) -> Word:
        unknown = set(changes) - set(EDITABLE_FIELDS)
        if unknown:
            raise ValidationFailure(f"You cannot edit: {', '.join(sorted(unknown))}.")
        word = self.get(word_id, lock=True)
        if word.status == sm.PUBLISHED:
            raise ValidationFailure("Unpublish this word (move it back to pending) before editing it.")
        if word.status not in (*sm.EDITABLE_STATES, sm.APPROVED):
            raise ValidationFailure(f"A {word.status.replace('_', ' ')} word cannot be edited.")
        before = self.to_draft(word).to_dict()
        draft, level = self.to_draft(word), word.level
        for key, value in changes.items():
            if key == "level":
                level = int(value)
            elif key == "definition":
                draft.senses[0].definition = str(value).strip()
            elif key == "example":
                draft.senses[0].examples = [str(value).strip()]
            elif key in ("synonyms", "antonyms", "related"):
                setattr(draft, key, [v.strip() for v in re.split(r"[,|]", str(value)) if v.strip()])
            else:
                setattr(draft, key, str(value).strip())
        from app.vocabulary.draft import parse_word      # full strict re-parse of the edited word
        parsed = parse_word(draft.to_dict())
        parsed.level = level
        report = check_word(parsed, level, index=self.load_index(exclude_id=word.id), freq=self.freq,
                            length_overrides=self.length_overrides(),
                            fuzzy_is_error=bool(self.settings.get("vocab_fuzzy_duplicate_is_error")))
        if not report.ok:
            raise ValidationFailure("That edit fails the automatic checks:\n- " + "\n- ".join(report.errors[:5]))
        word.headword, word.word_norm, word.lemma_norm = parsed.headword, normalize(parsed.headword), lemmatize(parsed.headword)
        word.word_length, word.level = report.length, level
        word.part_of_speech = parsed.part_of_speech
        word.etymology, word.common_mistakes, word.usage_note = parsed.etymology, parsed.common_mistakes, parsed.usage_note
        word.difficulty_score, word.frequency_zipf, word.review_flags = report.difficulty_score, report.zipf, report.warnings or None
        cat = self.category(parsed.topic) if parsed.topic else None
        word.category_id = cat.id if cat else None
        self._apply_children(word, parsed)
        try:
            self.session.flush()
        except IntegrityError:
            raise ValidationFailure("That headword already exists.") from None
        if word.status == sm.APPROVED:                   # an edit invalidates the approval
            word.status = sm.PENDING
            self._history(word, sm.APPROVED, sm.PENDING, actor, "edited after approval")
        self.session.add(VocabularyReview(word_id=word.id, reviewer=actor, action="edit",
                                          reason=", ".join(sorted(changes))[:300]))
        audit(self.session, actor, "vocabulary.edit", f"word:{word.id}", before, parsed.to_dict())
        self.session.flush()
        return word

    def _history(self, word: Word, old: str | None, new: str, actor: str, reason: str) -> None:
        self.session.add(WordStatusHistory(word_id=word.id, from_status=old, to_status=new, actor=actor, reason=reason[:300]))

    def pending_queue(self, limit: int = 1, after: tuple | None = None) -> list[Word]:
        """Oldest pending words first (stable order: created_at, id)."""
        stmt = select(Word).where(Word.status == sm.PENDING).order_by(Word.created_at, Word.id).limit(limit)
        if after is not None:
            stmt = stmt.where(or_(Word.created_at > after[0], and_(Word.created_at == after[0], Word.id > after[1])))
        return list(self.session.scalars(stmt))

    def pending_count(self) -> int:
        return self.session.scalar(select(func.count()).select_from(Word).where(Word.status == sm.PENDING)) or 0

    def bulk_publish_approved(self, actor: str, level: int | None = None, limit: int = 500) -> tuple[int, list[str]]:
        stmt = select(Word.id, Word.headword).where(Word.status == sm.APPROVED).order_by(Word.created_at).limit(limit)
        if level:
            stmt = stmt.where(Word.level == level)
        done, failed = 0, []
        for wid, head in list(self.session.execute(stmt)):
            try:
                with self.session.begin_nested():
                    self.transition(wid, sm.PUBLISHED, actor, "bulk publish of approved words")
                done += 1
            except ValidationFailure as exc:
                failed.append(f"{head}: {exc.user_message[:80]}")
        return done, failed

    # ------------------------------------------------------------ import
    def import_report(self, content: bytes, filename: str) -> ImportReport:
        from app.vocabulary.importer import build_report
        return build_report(content, filename, index=self.load_index(), freq=self.freq,
                            length_overrides=self.length_overrides())

    def persist_import(self, report: ImportReport, actor: str, *, source: str = "import") -> tuple[int, list[str]]:
        """Insert each accepted row in its own savepoint: one bad row cannot corrupt or block the others."""
        index = self.load_index()
        saved, errors = 0, []
        for row in report.accepted:
            try:
                with self.session.begin_nested():
                    self.create_word(row.draft, row.level, source=source, actor=actor,
                                     initial_status=sm.PENDING, index=index)
                saved += 1
            except ValidationFailure as exc:
                errors.append(f"Row {row.row} ({row.draft.headword}): {exc.user_message.splitlines()[0][:100]}")
        audit(self.session, actor, "vocabulary.import", "", None, {"saved": saved, "failed_rows": len(report.failures) + len(errors)})
        return saved, errors

    # ------------------------------------------------------------ learner read path (used by N4)
    def learner_visible_filter(self, learner_level: int | None, content_cap_level: int, *, include_next_level: bool = False):
        """SQLAlchemy WHERE clause: published words the learner may see. THE one rule N4 must use.

        For every level l <= ceiling the word must also be no longer than level l's length ceiling, so a long
        word mislabelled with a low level can never reach a beginner even if a row were inserted by hand.
        """
        ceiling = learner_ceiling(learner_level, content_cap_level)
        if include_next_level:
            ceiling = min(ceiling + 1, max(1, min(5, content_cap_level)))
        maxima = effective_max_lengths(self.length_overrides())
        return and_(Word.status == sm.PUBLISHED,
                    or_(*[and_(Word.level == lvl, Word.word_length <= maxima[lvl]) for lvl in range(1, ceiling + 1)]))

    # ------------------------------------------------------------ inventory
    def inventory(self) -> dict:
        low_level = int(self.settings.get("vocab_low_stock_threshold"))
        low_topic = int(self.settings.get("vocab_low_stock_topic_threshold"))
        status_rows = self.session.execute(select(Word.level, Word.status, func.count()).group_by(Word.level, Word.status))
        levels: dict[int, dict] = {lvl: {"published": 0, "pending_approval": 0, "approved": 0, "draft": 0}
                                   for lvl in range(1, 6)}
        for lvl, status, n in status_rows:
            levels[lvl][status] = n
        topic_rows = self.session.execute(
            select(Word.level, func.coalesce(WordCategory.name, "(no topic)"), func.count())
            .join(WordCategory, Word.category_id == WordCategory.id, isouter=True)
            .where(Word.status == sm.PUBLISHED).group_by(Word.level, WordCategory.name))
        topics: dict[int, dict[str, int]] = {lvl: {} for lvl in range(1, 6)}
        for lvl, name, n in topic_rows:
            topics[lvl][name] = n
        length_rows = self.session.execute(
            select(Word.level, func.min(Word.word_length), func.max(Word.word_length)).where(Word.status == sm.PUBLISHED)
            .group_by(Word.level))
        lengths = {lvl: (lo, hi) for lvl, lo, hi in length_rows}
        warnings = []
        for lvl in range(1, 6):
            if levels[lvl]["published"] < low_level:
                warnings.append(f"Level {lvl}: only {levels[lvl]['published']} published (minimum {low_level})")
            for name, n in topics[lvl].items():
                if n < low_topic:
                    warnings.append(f"Level {lvl} / {name}: only {n} published (minimum {low_topic})")
        top = lengths.get(5)
        if top is not None and top[1] < 20:
            warnings.append(f"Level 5 has no words over {top[1]} letters yet (the level allows up to 31)")
        return {"levels": levels, "topics": topics, "lengths": lengths, "warnings": warnings}

    # ------------------------------------------------------------ generation jobs
    def create_generation_job(self, req: GenerationRequest, actor: str, model_id: str = "") -> VocabularyGenerationJob:
        problems = validate_request(req)
        if problems:
            raise ValidationFailure("; ".join(problems))
        job_id = uuid.uuid4()
        slots = plan_slots(req.level, req.count, seed=str(job_id), overrides=self.length_overrides())
        job = VocabularyGenerationJob(
            id=job_id, requested_by=actor, count_requested=req.count, level=req.level, topic=req.topic.strip(),
            word_type=req.word_type, extras=sanitize_extras(req.extras), status="queued", model_id=model_id,
            length_plan=[s.to_dict() for s in slots])
        self.session.add(job)
        audit(self.session, actor, "vocabulary.generate_requested", f"job:{job_id}", None,
              {"count": req.count, "level": req.level, "topic": req.topic, "type": req.word_type})
        self.session.flush()
        return job

    def run_generation_step(self, job_id: uuid.UUID, batch: int, generator_factory) -> StepOutcome:
        """ONE bounded batch. Idempotent: a duplicate or stale delivery of the same step changes nothing."""
        job = self.session.scalar(select(VocabularyGenerationJob).where(VocabularyGenerationJob.id == job_id).with_for_update())
        if job is None or job.status in ("succeeded", "partial", "failed") or batch != job.batches_run:
            return StepOutcome(False, batch)
        job.status, job.started_at = "running", job.started_at or utcnow()
        slots = [Slot.from_dict(d) for d in job.length_plan]
        todo = next_batch(slots, int(self.settings.get("vocab_generation_batch_size")))
        req = GenerationRequest(job.count_requested, job.level, job.topic, job.word_type, job.extras)
        try:
            generator = generator_factory()
            job.model_id = getattr(generator, "model_id", job.model_id)
        except Exception as exc:  # noqa: BLE001  (misconfiguration: fail visibly, with an incident)
            return self._fail_job(job, exc)
        index = self.load_index()
        engine = GenerationEngine(generator, index=index, freq=self.freq, overrides=self.length_overrides(),
                                  max_attempts=int(self.settings.get("vocab_generation_max_attempts")))
        result = engine.run(req, todo, existing_words=index.headwords())

        created = 0
        for acc in result.accepted:
            try:
                with self.session.begin_nested():
                    self.create_word(acc.draft, job.level, source="ai", actor=f"ai:{job.model_id or 'gemini'}",
                                     initial_status=sm.PENDING, index=index, job_id=job.id, report=acc.report)
                created += 1
            except ValidationFailure:
                result.rejected.append(_rej(acc.draft.headword))
                self._unfill(result.slots, acc.report.length)
        for filled in result.slots:                       # fold this batch's fills back into the job plan
            for s in slots:
                if (s.lo, s.hi) == (filled.lo, filled.hi):
                    s.filled += filled.filled
        job.length_plan = [s.to_dict() for s in slots]
        job.words_created += created
        job.words_rejected += len(result.rejected)
        job.batches_run += 1
        summary = dict(job.result_summary or {})
        summary.update(fill=[s.to_dict() for s in slots], histogram_last_batch=result.length_histogram(),
                       attempts_last_batch=result.attempts, unparseable_attempts=result.unparseable_attempts +
                       summary.get("unparseable_attempts", 0), provider_errors=result.provider_errors +
                       summary.get("provider_errors", 0), last_error=result.last_error[:200],
                       sample_rejections=(summary.get("sample_rejections", []) +
                                          [f"{r.headword}: {r.reasons[0][:90]}" for r in result.rejected])[:12])
        job.result_summary = summary

        remaining = sum(s.remaining for s in slots)
        max_batches = math.ceil(job.count_requested / max(1, int(self.settings.get("vocab_generation_batch_size")))) + 3
        if remaining == 0:
            job.status, job.finished_at = "succeeded", utcnow()
            return StepOutcome(False, job.batches_run)
        if created == 0:                                   # a whole batch produced nothing usable
            if job.words_created == 0:
                return self._fail_job(job, RuntimeError(
                    f"generation produced no usable words (last error: {result.last_error or 'all words rejected'})"))
            job.status, job.finished_at = "partial", utcnow()
            return StepOutcome(False, job.batches_run)
        if job.batches_run >= max_batches:
            job.status, job.finished_at = "partial", utcnow()
            return StepOutcome(False, job.batches_run)
        return StepOutcome(True, job.batches_run)

    @staticmethod
    def _unfill(slots: list[Slot], length: int) -> None:
        for s in slots:
            if s.contains(length) and s.filled > 0:
                s.filled -= 1
                return

    def _fail_job(self, job: VocabularyGenerationJob, exc: Exception) -> StepOutcome:
        from app.core.redaction import redact_text
        job.status, job.finished_at = "failed", utcnow()
        job.error = redact_text(f"{type(exc).__name__}: {exc}")[:900]
        return StepOutcome(False, job.batches_run, failed=exc)

    def mark_job_failed(self, job_id: uuid.UUID, reason: str) -> None:
        job = self.session.get(VocabularyGenerationJob, job_id)
        if job is not None and job.status in ("queued", "running"):
            from app.core.redaction import redact_text
            job.status, job.finished_at, job.error = "failed", utcnow(), redact_text(reason)[:900]

    def reap_stuck_jobs(self) -> list[uuid.UUID]:
        from datetime import timedelta
        minutes = int(self.settings.get("vocab_stuck_job_minutes"))
        now = utcnow()
        stale = self.session.scalars(select(VocabularyGenerationJob).where(
            or_(and_(VocabularyGenerationJob.status == "running",
                     VocabularyGenerationJob.updated_at < now - timedelta(minutes=minutes)),
                and_(VocabularyGenerationJob.status == "queued",
                     VocabularyGenerationJob.updated_at < now - timedelta(minutes=max(60, minutes * 4)))))
            .with_for_update(skip_locked=True)).all()
        for job in stale:
            job.status, job.finished_at = "failed", now
            job.error = "Stopped making progress; marked failed by the reaper. Start a new job to retry."
        self.session.flush()
        return [j.id for j in stale]


def _rej(headword: str):
    from app.vocabulary.generation import Rejection
    return Rejection(headword, ["could not be saved"])
