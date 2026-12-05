"""Provider-neutral interface (stdlib only). L1 replaces the implementation, never this contract."""
from __future__ import annotations

from typing import Protocol


class GeneratorError(Exception):
    """The model call failed or returned nothing usable. `retryable` tells the engine whether to try again."""

    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


class TextGenerator(Protocol):
    model_id: str

    def generate_json(self, *, system: str, prompt: str, temperature: float = 0.7, timeout: float = 40.0) -> str:
        """Return the raw model text (expected to be JSON). Raise GeneratorError on failure."""
        ...
