"""Thin Gemini provider: ONE key, ONE configured model (phase N3). Sits behind the TextGenerator interface so
phase L1 (multi-key failover, per-task models, usage/cost) can replace it without touching vocabulary code.

The model id comes from configuration (`GEMINI_MODEL_ID`), never hard-coded: record the id verified in N0.
Prompts must contain no Telegram IDs or usernames; learner text is never sent from this phase.
"""
from __future__ import annotations

from app.core.errors import FatalError
from app.gemini.base import GeneratorError, TextGenerator  # noqa: F401  (re-exported)


def _new_client(timeout: float):
    import httpx  # lazy: keeps stdlib-only modules importable without it

    return httpx.Client(timeout=timeout)


class GeminiProvider:
    ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, api_key: str, model_id: str, *, http_client=None):
        if not api_key or not model_id:
            raise FatalError("Gemini is not configured (GEMINI_API_KEY and GEMINI_MODEL_ID are required)")
        self._key, self.model_id, self._client = api_key, model_id, http_client

    def generate_json(self, *, system: str, prompt: str, temperature: float = 0.7, timeout: float = 40.0) -> str:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
        }
        client = self._client or _new_client(timeout)
        try:
            resp = client.post(self.ENDPOINT.format(model=self.model_id), json=body,
                               headers={"x-goog-api-key": self._key, "Content-Type": "application/json"})
        except Exception as exc:  # noqa: BLE001 - httpx errors are classified by name (httpx is imported lazily)
            if "Timeout" in type(exc).__name__:
                raise GeneratorError("model call timed out", retryable=True) from exc
            raise GeneratorError(f"model call failed ({type(exc).__name__})", retryable=True) from exc
        finally:
            if self._client is None:
                client.close()
        if resp.status_code in (401, 403):
            raise GeneratorError("model rejected the API key", retryable=False)
        if resp.status_code == 404:
            raise GeneratorError("model id not found; check GEMINI_MODEL_ID", retryable=False)
        if resp.status_code == 429 or resp.status_code >= 500:
            raise GeneratorError(f"model busy or rate limited (HTTP {resp.status_code})", retryable=True)
        if resp.status_code != 200:
            raise GeneratorError(f"model returned HTTP {resp.status_code}", retryable=False)
        try:
            data = resp.json()
            cand = data["candidates"][0]
            parts = cand.get("content", {}).get("parts", [])
            text = "".join(p.get("text", "") for p in parts)
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            raise GeneratorError("model response had no usable text", retryable=True) from exc
        if not text.strip():
            raise GeneratorError(f"model returned no text (finish: {cand.get('finishReason', 'unknown')})", retryable=True)
        return text


def get_generator() -> TextGenerator:
    from app.core.config import get_settings   # lazy: keeps this module importable without pydantic

    s = get_settings()
    return GeminiProvider(s.gemini_api_key, s.gemini_model_id)
