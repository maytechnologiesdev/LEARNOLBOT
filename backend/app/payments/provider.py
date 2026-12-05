"""PaymentProvider interface. N5 ships only the manual (bank transfer + admin verification) implementation.
A card/transfer gateway can be added later behind the same interface without touching subscriptions or activation."""
from __future__ import annotations

from typing import Protocol


class PaymentProvider(Protocol):
    name: str

    def requires_manual_verification(self) -> bool: ...


class ManualProvider:
    name = "manual"

    def requires_manual_verification(self) -> bool:
        return True


def get_provider() -> PaymentProvider:
    return ManualProvider()
