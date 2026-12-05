"""Load a seed/bulk file into the bank.

    cd backend && PYTHONPATH=..:. python -m app.vocabulary.seed.load_seed app/vocabulary/seed/starter_seed_v1.json
    ... --publish --confirm-reviewed     # ONLY after a human has reviewed every word

Default: words land in PENDING APPROVAL (v1 rule: a human reviews before learners see anything).
"""
from __future__ import annotations

import argparse
import pathlib

from app.core.settings_service import SettingsService
from app.database.session import sync_session
from app.vocabulary import state_machine as sm
from app.vocabulary.service import VocabularyService

ACTOR = "system:seed"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--confirm-reviewed", action="store_true", help="required with --publish")
    args = ap.parse_args()
    if args.publish and not args.confirm_reviewed:
        raise SystemExit("--publish needs --confirm-reviewed: a human must review seed words first.")
    path = pathlib.Path(args.path)
    with sync_session() as session:
        SettingsService(session).ensure_defaults()
        svc = VocabularyService(session)
        svc.seed_categories()
        report = svc.import_report(path.read_bytes(), path.name)
        print(report.summary())
        if report.file_error:
            raise SystemExit(1)
        saved, errors = svc.persist_import(report, ACTOR, source="seed")
        print(f"saved {saved} as pending approval")
        for line in errors:
            print("  not saved:", line)
        if args.publish:
            from sqlalchemy import select
            from app.database.models import Word
            ids = list(session.scalars(select(Word.id).where(Word.status == sm.PENDING, Word.source == "seed")))
            for wid in ids:
                svc.transition(wid, sm.APPROVED, ACTOR, "seed bank reviewed by owner")
                svc.transition(wid, sm.PUBLISHED, ACTOR, "seed bank reviewed by owner")
            print(f"published {len(ids)} words")


if __name__ == "__main__":
    main()
