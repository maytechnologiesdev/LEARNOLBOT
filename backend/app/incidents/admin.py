"""Incident workflow from the admin bot: investigating / resolved / reopen. Audited; requires incidents.manage."""
from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from app.administration.audit import audit
from app.core.errors import ValidationFailure
from app.database.models import Incident
from app.subscriptions import rules

STATUSES = ("open", "investigating", "resolved")


def set_status(session: Session, actor: rules.Actor, incident_id: uuid.UUID, status: str) -> Incident:
    rules.require(actor, "incidents.manage")
    if status not in STATUSES:
        raise ValidationFailure("Unknown incident status.")
    inc = session.get(Incident, incident_id, with_for_update=True)
    if inc is None:
        raise ValidationFailure("Incident not found.")
    if inc.status == status:
        raise ValidationFailure(f"That incident is already {status}.")
    before = {"status": inc.status}
    inc.status = status
    if status == "resolved":
        inc.last_alerted_at = None            # if it comes back it may alert again straight away
    audit(session, actor.id, "incident.status", str(inc.id), before, {"status": status})
    return inc
