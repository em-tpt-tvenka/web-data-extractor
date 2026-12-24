"""Embeddings for guidance chunks: a configurable provider (``ollama`` by
default -- local/self-hosted, no per-call cost; ``gemini`` as an optional
alternative reusing the configured Gemini key, only if that key's account has
a model supporting ``embedContent``).

Raises ``LLMUnavailable``/``LLMError`` on any failure (no key/endpoint
configured, provider unreachable, a malformed or non-finite vector); callers
store chunks without vectors in that case -- spec-based exact-match guidance
still works, only supplementary semantic retrieval is unavailable, and the
keyword-overlap fallback (app/reporting/guidance/retrieval_service.py) covers
retrieval either way.

``is_query=True`` applies the model-recommended retrieval-instruction
formatting to the text (Qwen3-Embedding's documented instruct-query prefix for
``ollama``; Gemini's ``taskType`` for ``gemini``) -- document chunks at
ingestion time are never reformatted this way, only the one query text at
retrieval time, so query and passage vectors stay in the format each model
was tuned on.
"""

from __future__ import annotations

import math

from app.core.config import settings
from app.reporting.llm._http import post_json
from app.reporting.llm.base import LLMError, LLMUnavailable


def _validate_vectors(vectors: list[list[float]], expected_dim: int) -> None:
    for v in vectors:
        if len(v) != expected_dim:
            raise LLMError(
                f"embedding dimension mismatch: got {len(v)}, expected "
                f"guidance_embedding_dimensions={expected_dim} -- is the configured model "
                "the one guidance_embedding_dimensions was set for?")
        if not all(math.isfinite(x) for x in v):
            raise LLMError("embedding provider returned a non-finite value (NaN/Inf)")
        if not any(v):
            raise LLMError("embedding provider returned an all-zero vector")


async def _embed_ollama(texts: list[str], *, is_query: bool) -> list[list[float]]:
    base_url = settings.guidance_embedding_base_url.rstrip("/")
    model = settings.guidance_embedding_model
    instruction = settings.guidance_embedding_query_instruction if is_query else ""
    batch_size = max(1, settings.guidance_embedding_batch_size)
    vectors: list[list[float]] = []
    for i in range(0, len(texts), batch_size):
        batch = [f"{instruction}{t}" for t in texts[i:i + batch_size]]
        data = await post_json(
            f"{base_url}/api/embed", payload={"model": model, "input": batch},
            timeout=settings.guidance_embedding_timeout, retries=settings.llm_max_retries,
        )
        embeddings = data.get("embeddings")
        if not embeddings:
            # Ollama reports an unpulled/unknown model as HTTP 200 with an
            # {"error": ...} body, not an HTTP error status.
            raise LLMError(data.get("error") or "ollama returned no 'embeddings' field")
        vectors.extend(embeddings)
    return vectors


async def _embed_gemini(texts: list[str], *, is_query: bool) -> list[list[float]]:
    if not settings.gemini_api_key:
        raise LLMUnavailable("gemini_api_key is not set; guidance embeddings need a configured provider")
    base_url = settings.gemini_base_url.rstrip("/")
    model = settings.guidance_embedding_model
    url = f"{base_url}/v1beta/models/{model}:batchEmbedContents"
    task_type = "RETRIEVAL_QUERY" if is_query else "RETRIEVAL_DOCUMENT"
    batch_size = max(1, settings.guidance_embedding_batch_size)
    vectors: list[list[float]] = []
    for i in range(0, len(texts), batch_size):
        batch = texts[i:i + batch_size]
        body = {"requests": [
            {"model": f"models/{model}", "content": {"parts": [{"text": t}]}, "taskType": task_type}
            for t in batch
        ]}
        data = await post_json(
            url, payload=body, headers={"x-goog-api-key": settings.gemini_api_key},
            timeout=settings.llm_timeout, retries=settings.llm_max_retries,
        )
        vectors.extend(e["values"] for e in data["embeddings"])
    return vectors


async def embed_texts(texts: list[str], *, is_query: bool = False) -> list[list[float]]:
    if not texts:
        return []
    provider = settings.guidance_embedding_provider
    if provider == "ollama":
        vectors = await _embed_ollama(texts, is_query=is_query)
    elif provider == "gemini":
        vectors = await _embed_gemini(texts, is_query=is_query)
    else:
        raise LLMUnavailable(f"unknown guidance_embedding_provider '{provider}'")
    _validate_vectors(vectors, settings.guidance_embedding_dimensions)
    return vectors


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    return dot / (norm_a * norm_b) if norm_a and norm_b else 0.0
