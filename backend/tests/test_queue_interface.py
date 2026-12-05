import pytest

from app.core import queue as queue_mod
from app.core.config import get_settings


def test_serverless_queue_is_a_clear_stub(monkeypatch):
    monkeypatch.setenv("QUEUE_BACKEND", "serverless")
    get_settings.cache_clear()
    with pytest.raises(NotImplementedError, match="L9"):
        queue_mod.get_queue().enqueue("x", {})
    get_settings.cache_clear()


def test_core_never_imports_celery_aiogram_or_cloud_sdk():
    import pathlib
    import re
    banned = re.compile(r"^\s*(import|from)\s+(celery|aiogram|boto3|google\.cloud|botocore)\b", re.M)
    for p in pathlib.Path("app/core").glob("*.py"):
        assert not banned.search(p.read_text()), f"{p} imports a banned framework"
