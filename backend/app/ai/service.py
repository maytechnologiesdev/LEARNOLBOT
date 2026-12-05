"""L4 learner-facing AI features. Objective scoring stays in code; the model only writes feedback/explanations/questions."""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import prompts, schemas
from app.ai.gateway import AIGateway
from app.core.errors import ValidationFailure
from app.database.base import utcnow
from app.database.models import QuizQuestion, SentenceAttempt, UserWord, Word, WordExplanation
from app.learning_engine.repository import to_facts

DEEP_MIN_LEVEL = 4        # Advanced and Expert


class AssistService:
    def __init__(self, session: AsyncSession, gateway: AIGateway):
        self.session = session
        self.gw = gateway

    async def _word(self, word_id: uuid.UUID) -> Word:
        w = await self.session.get(Word, word_id)
        if w is None or not w.senses:
            raise ValidationFailure("I couldn't find that word.")
        return w

    async def _learner_owns(self, user_id: uuid.UUID, word_id: uuid.UUID) -> None:
        if await self.session.scalar(select(UserWord.id).where(UserWord.user_id == user_id, UserWord.word_id == word_id)) is None:
            raise ValidationFailure("You can only practise words you've already received.")

    # ------------------------------------------------------------ sentence feedback
    async def evaluate_sentence(self, *, user_id: uuid.UUID, user_key: str, tier: str, tz: str, level: int,
                                word_id: uuid.UUID, sentence: str) -> schemas.SentenceScores:
        clean = prompts.sanitize_learner_text(sentence)
        if len(clean.split()) < 3:
            raise ValidationFailure("Please write a full sentence (at least 3 words) using the word.")
        await self._learner_owns(user_id, word_id)
        w = await self._word(word_id)
        await self.gw.check_allowed(self.session, user_key, tier, tz)
        scores, _ = await self.gw.run_json(
            self.session, build_prompt=lambda note: prompts.sentence_prompt(w.headword, w.senses[0].definition, level, clean, note),
            parse=schemas.parse_sentence_scores)
        self.session.add(SentenceAttempt(user_id=user_id, word_id=word_id, sentence=clean, scores=scores.as_dict()))
        await self.session.flush()
        await self.gw.record_use(user_key, tz)
        return scores

    # ------------------------------------------------------------ deeper explanation (cached for everyone)
    async def explanation(self, *, user_id: uuid.UUID, user_key: str, tier: str, tz: str, word_id: uuid.UUID) -> schemas.Explanation:
        w = await self._word(word_id)
        if w.level < DEEP_MIN_LEVEL:
            raise ValidationFailure("Deeper explanations are for Advanced and Expert words.")
        await self._learner_owns(user_id, word_id)
        cached = await self.session.scalar(select(WordExplanation).where(WordExplanation.word_id == word_id, WordExplanation.band == "deep"))
        if cached:
            c = cached.content
            return schemas.Explanation(c["nuance"], tuple(tuple(x) for x in c.get("contrasts", [])))
        await self.gw.check_allowed(self.session, user_key, tier, tz)
        facts = to_facts(w)
        exp, model = await self.gw.run_json(
            self.session, build_prompt=lambda note: prompts.explanation_prompt(w.headword, w.part_of_speech, facts.definition,
                                                                               list(facts.synonyms), w.level, note),
            parse=schemas.parse_explanation)
        await self.session.execute(pg_insert(WordExplanation).values(
            word_id=word_id, band="deep", content={"nuance": exp.nuance, "contrasts": [list(c) for c in exp.contrasts]},
            model_id=model, created_at=utcnow()).on_conflict_do_nothing(constraint="uq_word_explanations_band"))
        await self.gw.record_use(user_key, tz)
        return exp

    # ------------------------------------------------------------ tutoring hints + advanced questions
    async def tutor_hint(self, *, word_id: uuid.UUID, failures: int) -> str:
        cached = await self.session.scalar(select(WordExplanation).where(WordExplanation.word_id == word_id, WordExplanation.band == "tutor"))
        if cached:
            return cached.content["hint"]
        w = await self._word(word_id)
        hint, model = await self.gw.run_json(self.session, build_prompt=lambda note: prompts.hint_prompt(
            w.headword, w.senses[0].definition, failures, note), parse=schemas.parse_hint)
        await self.session.execute(pg_insert(WordExplanation).values(
            word_id=word_id, band="tutor", content={"hint": hint}, model_id=model, created_at=utcnow())
            .on_conflict_do_nothing(constraint="uq_word_explanations_band"))
        return hint

    async def ensure_advanced_question(self, word_id: uuid.UUID) -> bool:
        """One cached AI question per advanced word (shared by all learners). True if one now exists."""
        w = await self._word(word_id)
        if w.level < DEEP_MIN_LEVEL:
            return False
        if await self.session.scalar(select(QuizQuestion.id).where(QuizQuestion.word_id == word_id, QuizQuestion.source == "ai")):
            return True
        qtype = schemas.ADVANCED_TYPES[word_id.int % 2]
        q, _ = await self.gw.run_json(self.session, build_prompt=lambda note: prompts.advanced_question_prompt(
            w.headword, w.senses[0].definition, qtype, w.level, note), parse=schemas.parse_advanced_question)
        self.session.add(QuizQuestion(word_id=word_id, qtype=q["type"], level=w.level, payload=q, source="ai"))
        await self.session.flush()
        return True
