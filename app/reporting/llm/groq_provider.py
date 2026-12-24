"""Optional Groq provider (OpenAI-compatible chat completions).

Never auto-chained: app/reporting/llm/factory.py's get_provider_chain() only
ever auto-adds OpenRouter as a secondary. This provider is only used if
llm_provider is explicitly set to "groq" -- a deliberate choice, not a
fallback. Verified against a live account (model catalog, structured-output
fidelity against the real SectionInsightOut schema, free-tier rate limits)
using synthetic/non-sensitive prompts only -- see docs/REPORT_GUIDANCE_SYSTEM.md's
Groq section. The free tier is rate-limited (100 requests / 8,000 tokens per
window at evaluation time); re-check before relying on it for production
report volume.
"""

from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.reporting.llm._http import extract_json, post_json
from app.reporting.llm.base import BaseLLMProvider, LLMError, LLMUnavailable


class GroqProvider(BaseLLMProvider):
    name = "groq"

    def __init__(self) -> None:
        if not settings.groq_api_key:
            raise LLMUnavailable("groq_api_key is not set")
        self.api_key = settings.groq_api_key
        self.model = settings.groq_model
        self.base_url = settings.groq_base_url.rstrip("/")

    async def generate_structured(
        self, prompt: str, response_schema: dict[str, Any]
    ) -> dict[str, Any]:
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content":
                    "You are a market-research analyst. Respond with a single JSON "
                    "object only. Use only the numbers provided; never invent data."},
                {"role": "user", "content": prompt},
            ],
            "temperature": settings.llm_temperature,
            "response_format": {"type": "json_object"},
        }
        headers = {"Authorization": f"Bearer {self.api_key}"}
        data = await post_json(
            f"{self.base_url}/chat/completions",
            payload=body,
            headers=headers,
            timeout=settings.llm_timeout,
            retries=settings.llm_max_retries,
        )
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError) as exc:
            raise LLMError(f"unexpected Groq response shape: {exc}") from exc
        return extract_json(text)
