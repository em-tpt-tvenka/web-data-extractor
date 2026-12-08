"""Local Ollama provider (http://localhost:11434)."""

from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.reporting.llm._http import _httpx, extract_json, post_json
from app.reporting.llm.base import BaseLLMProvider, LLMError, LLMUnavailable


class OllamaProvider(BaseLLMProvider):
    name = "ollama"

    def __init__(self) -> None:
        self.base_url = settings.ollama_base_url.rstrip("/")
        self.model = settings.ollama_model

    async def available(self) -> bool:
        # /api/tags is GET-only; a POST here reports 405 even when Ollama is healthy.
        try:
            httpx = _httpx()
            async with httpx.AsyncClient(timeout=5) as client:
                resp = await client.get(f"{self.base_url}/api/tags")
            return resp.status_code < 400
        except Exception:
            return False

    async def generate_structured(
        self, prompt: str, response_schema: dict[str, Any]
    ) -> dict[str, Any]:
        body = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "format": response_schema or "json",
            "options": {"temperature": settings.llm_temperature},
        }
        data = await post_json(
            f"{self.base_url}/api/generate",
            payload=body,
            timeout=settings.llm_timeout,
            retries=settings.llm_max_retries,
        )
        text = data.get("response")
        if not text:
            # Ollama reports a bad request (e.g. a model that isn't pulled) as HTTP 200
            # with an {"error": ...} body, not an HTTP error status.
            reason = data.get("error") or "ollama returned no 'response' field"
            raise LLMError(reason)
        return extract_json(text)
