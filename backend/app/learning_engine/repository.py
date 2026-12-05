"""Shared DB helpers: Word rows -> plain facts/cards, learner stats. Async."""
from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import UserWord, Word
from app.learning_engine.quiz_builder import WordFacts
from app.learning_engine.word_card import CardWord


def to_facts(w: Word) -> WordFacts | None:
    if not w.senses:
        return None
    s = w.senses[0]
    return WordFacts(str(w.id), w.headword, w.part_of_speech, s.definition, tuple(e.sentence for e in s.examples),
                     tuple(x.term for x in w.synonyms), tuple(x.term for x in w.antonyms), w.level)


def to_card(w: Word) -> CardWord:
    pron = w.pronunciation
    return CardWord(
        headword=w.headword, pos=w.part_of_speech, level=w.level,
        definitions=tuple(s.definition for s in w.senses) or ("(no definition yet)",),
        examples=tuple(e.sentence for s in w.senses for e in s.examples),
        synonyms=tuple(x.term for x in w.synonyms), antonyms=tuple(x.term for x in w.antonyms),
        related=tuple(x.term for x in w.related), ipa=pron.ipa if pron else "", syllables=pron.syllables if pron else "",
        etymology=w.etymology, common_mistakes=w.common_mistakes, usage_note=w.usage_note,
        topic=w.category.name if w.category else "")


async def get_words(session: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, Word]:
    if not ids:
        return {}
    rows = await session.scalars(select(Word).where(Word.id.in_(ids)))
    return {w.id: w for w in rows}


async def learner_counts(session: AsyncSession, user_id: uuid.UUID) -> tuple[int, int]:
    learned = await session.scalar(select(func.count()).select_from(UserWord).where(UserWord.user_id == user_id)) or 0
    mastered = await session.scalar(select(func.count()).select_from(UserWord).where(
        UserWord.user_id == user_id, UserWord.status == "mastered")) or 0
    return learned, mastered
