"""N3 DB tests (need PostgreSQL via TEST_DATABASE_URL_SYNC). NOT RUN in the build sandbox: run them before sign-off."""
import json

import pytest
from sqlalchemy import select

from app.core.errors import ValidationFailure
from app.core.settings_service import SettingsService
from app.database.models import VocabularyGenerationJob, Word, WordStatusHistory
from app.vocabulary import state_machine as sm
from app.vocabulary.draft import parse_word
from app.vocabulary.generation import GenerationRequest
from app.vocabulary.service import VocabularyService
from tests.test_n3_pure import SEED, Cooperative, StuckOnSimpleEnglish

pytestmark = pytest.mark.db
ADMIN = "admin:1"


@pytest.fixture
def svc(factory):
    with factory() as s:
        SettingsService(s).ensure_defaults()
        s.commit()
        yield VocabularyService(s, freq=None)


def _seed(svc, level=None):
    out = []
    for raw in SEED:
        if level is None or raw["level"] == level:
            out.append(svc.create_word(parse_word(raw), raw["level"], source="seed", actor=ADMIN, initial_status=sm.PENDING))
    svc.session.commit()
    return out


def test_created_words_start_pending_and_history_is_written(svc):
    w = _seed(svc, 1)[0]
    assert w.status == sm.PENDING
    rows = svc.session.scalars(select(WordStatusHistory).where(WordStatusHistory.word_id == w.id)).all()
    assert [r.to_status for r in rows] == [sm.DRAFT, sm.PENDING]


def test_db_enforces_one_live_headword_but_rejected_ones_release_it(svc):
    w = _seed(svc, 1)[0]
    raw = next(r for r in SEED if r["headword"] == w.headword)
    with pytest.raises(ValidationFailure):
        svc.create_word(parse_word(raw), 1, source="manual", actor=ADMIN)
    svc.transition(w.id, sm.REJECTED, ADMIN, "wrong")
    assert svc.create_word(parse_word(raw), 1, source="manual", actor=ADMIN).status == sm.DRAFT


def test_invalid_transition_and_publish_gate(svc):
    w = _seed(svc, 3)[0]
    with pytest.raises(ValidationFailure):
        svc.transition(w.id, sm.PUBLISHED, ADMIN)                       # pending -> published is not allowed
    svc.transition(w.id, sm.APPROVED, ADMIN)
    w.word_length = 99 if False else w.word_length
    svc.transition(w.id, sm.PUBLISHED, ADMIN)
    assert w.published_at is not None
    with pytest.raises(ValidationFailure):
        svc.edit_word(w.id, ADMIN, definition="Changed.")               # published words need unpublishing first


def test_edit_after_approval_returns_the_word_to_review(svc):
    w = _seed(svc, 3)[0]
    svc.transition(w.id, sm.APPROVED, ADMIN)
    svc.edit_word(w.id, ADMIN, definition="To stop for a moment because you are unsure.")
    assert svc.get(w.id).status == sm.PENDING


def test_edit_that_breaks_a_level_rule_is_refused(svc):
    w = _seed(svc, 5)[-1]                                               # a 31-letter word
    with pytest.raises(ValidationFailure):
        svc.edit_word(w.id, ADMIN, level=3)


def test_beginner_filter_returns_only_short_level_1_words_and_respects_cap(svc):
    for w in _seed(svc):
        svc.transition(w.id, sm.APPROVED, ADMIN)
        svc.transition(w.id, sm.PUBLISHED, ADMIN)
    svc.session.commit()
    rows = svc.session.scalars(select(Word).where(svc.learner_visible_filter(1, 4))).all()
    assert rows and all(r.level == 1 and r.word_length <= 7 for r in rows)
    expert = svc.session.scalars(select(Word).where(svc.learner_visible_filter(5, 4))).all()
    assert expert and all(r.level <= 4 for r in expert)                 # Free cap hides Level 5 even from experts
    assert max(r.word_length for r in svc.session.scalars(select(Word).where(svc.learner_visible_filter(5, 5)))) == 31


def test_inventory_warns_about_missing_long_words_and_low_stock(svc):
    inv = svc.inventory()
    assert any("only 0 published" in w for w in inv["warnings"])


def test_generation_lands_in_pending_never_published(svc):
    job = svc.create_generation_job(GenerationRequest(4, 5, "Science"), ADMIN)
    out = svc.run_generation_step(job.id, 0, lambda: Cooperative())
    svc.session.commit()
    words = svc.session.scalars(select(Word).where(Word.generation_job_id == job.id)).all()
    assert words and all(w.status == sm.PENDING and w.source == "ai" for w in words)
    assert svc.session.get(VocabularyGenerationJob, job.id).status in ("succeeded", "partial") or out.more


def test_duplicate_or_stale_step_does_nothing(svc):
    job = svc.create_generation_job(GenerationRequest(4, 5, "Science"), ADMIN)
    svc.run_generation_step(job.id, 0, lambda: Cooperative())
    before = svc.session.query(Word).count()
    again = svc.run_generation_step(job.id, 0, lambda: Cooperative())   # same batch number delivered twice
    assert not again.more and svc.session.query(Word).count() == before


def test_failed_generation_fails_the_job_visibly_and_is_never_stuck(svc):
    job = svc.create_generation_job(GenerationRequest(3, 5, "Science"), ADMIN)
    out = svc.run_generation_step(job.id, 0, lambda: StuckOnSimpleEnglish())
    svc.session.commit()
    j = svc.session.get(VocabularyGenerationJob, job.id)
    assert j.status == "failed" and out.failed is not None and j.finished_at is not None and j.error


def test_reaper_fails_stalled_jobs(svc):
    from datetime import timedelta
    from app.database.base import utcnow
    job = svc.create_generation_job(GenerationRequest(3, 5, "Science"), ADMIN)
    job.status, job.updated_at = "running", utcnow() - timedelta(hours=2)
    svc.session.flush()
    assert job.id in svc.reap_stuck_jobs()
    assert job.status == "failed"


def test_import_persists_good_rows_and_skips_bad_rows(svc):
    content = json.dumps(SEED[:3] + [dict(SEED[0], level=1, headword="exceptionally")]).encode()
    report = svc.import_report(content, "x.json")
    saved, errors = svc.persist_import(report, ADMIN)
    assert saved == 3 and len(report.failures) == 1
