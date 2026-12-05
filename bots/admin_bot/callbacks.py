"""Admin callback data (<= 64 bytes).

    rv:n                 next word in the review queue
    rv:a:<word_id>       approve          rv:p:<word_id>  approve + publish
    rv:r:<word_id>       reject (asks for a reason)   rv:x:<word_id>  archive (asks for a reason)
    lk:r:<lockout_id>    reset a learner's activation-code limit
    rv:e:<word_id>       show edit help   rv:s:<word_id>  skip
"""
from __future__ import annotations

from app.core.messaging import callback_fits

SEP = ":"


def build(*parts: object) -> str:
    data = SEP.join(str(p) for p in parts)
    if not callback_fits(data):
        raise ValueError(f"callback data too long: {data!r}")
    return data


def parse(data: str | None) -> tuple[str, ...]:
    return tuple(data.split(SEP)) if data else ()
