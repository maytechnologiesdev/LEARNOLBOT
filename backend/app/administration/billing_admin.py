"""Admin-bot helpers around payment requests (sync Session). The rules live in PaymentService / ActivationService."""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailure
from app.database.models import Payment, PaymentRequest


def request_by_reference(session: Session, reference: str) -> PaymentRequest:
    req = session.scalar(select(PaymentRequest).where(PaymentRequest.reference == reference))
    if req is None:
        raise ValidationFailure("I could not find a payment request with that reference.")
    return req


def request_by_id(session: Session, request_id: uuid.UUID) -> PaymentRequest:
    req = session.get(PaymentRequest, request_id)
    if req is None:
        raise ValidationFailure("I could not find that payment request.")
    return req


def payment_for(session: Session, request_id: uuid.UUID) -> Payment | None:
    return session.scalar(select(Payment).where(Payment.request_id == request_id))
