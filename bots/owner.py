"""The server operator's tool for the bot owner.

    cd backend && PYTHONPATH=..:. python -m bots.owner show     # who owns the bot now
    cd backend && PYTHONPATH=..:. python -m bots.owner reset    # forget the bound owner (account lost or changed); the next private message from
                                                                # @OWNER_TELEGRAM_USERNAME binds the new account
"""
from __future__ import annotations

import sys

from app.administration import owner
from app.database.session import sync_session


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "show"
    with sync_session() as s:
        if command == "show":
            print(owner.describe(s))
            return 0
        if command == "reset":
            print("owner binding removed" if owner.reset_owner(s, "operator:cli") else "there was no bound owner")
            s.commit()
            return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
