from __future__ import annotations

from app.core.config import settings
from app.core.logging import get_logger
from app.reporting.llm.base import BaseLLMProvider, LLMUnavailable

_log = get_logger("reporting.llm.factory")


def get_provider(name: str | None = None) -> BaseLLMProvider | None:
    provider = (name or settings.llm_provider or "fallback").lower()
    if provider in ("fallback", "none", "deterministic", ""):
        return None
    try:
        if provider == "ollama":
            from app.reporting.llm.ollama_provider import OllamaProvider
            return OllamaProvider()
        if provider == "gemini":
            from app.reporting.llm.gemini_provider import GeminiProvider
            return GeminiProvider()
        if provider == "openrouter":
            from app.reporting.llm.openrouter_provider import OpenRouterProvider
            return OpenRouterProvider()
        if provider == "groq":
            from app.reporting.llm.groq_provider import GroqProvider
            return GroqProvider()
    except LLMUnavailable as exc:
        _log.warning("event=provider_unavailable provider=%s reason=%s", provider, exc)
        return None
    _log.warning("event=unknown_provider provider=%s falling_back", provider)
    return None


def get_provider_chain(name: str | None = None) -> list[BaseLLMProvider]:
    """Ordered providers to try for a report: the requested/configured
    provider first, then OpenRouter as an automatic secondary (if configured
    and not already the primary) before the deterministic narrator takes
    over. An explicit "fallback" request is never chained -- it means no LLM
    at all, not "try harder"."""
    primary_name = (name or settings.llm_provider or "fallback").lower()
    if primary_name in ("fallback", "none", "deterministic", ""):
        return []

    chain: list[BaseLLMProvider] = []
    primary = get_provider(primary_name)
    if primary is not None:
        chain.append(primary)

    if primary_name != "openrouter" and settings.openrouter_api_key:
        secondary = get_provider("openrouter")
        if secondary is not None:
            chain.append(secondary)

    return chain
