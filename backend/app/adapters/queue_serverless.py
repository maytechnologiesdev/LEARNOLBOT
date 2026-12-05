"""SERVERLESS MODE queue. STUB until phase L9 (listed in docs/KNOWN_GAPS.md)."""
from __future__ import annotations


class ServerlessQueue:
    def enqueue(self, *args, **kwargs):
        raise NotImplementedError("Serverless queue backend is not implemented until phase L9. Use QUEUE_BACKEND=celery.")

    def ping(self) -> bool:
        raise NotImplementedError("Serverless queue backend is not implemented until phase L9.")
