"""Batched LLM classification of reviews, on the existing provider layer
(app.reporting.llm: Gemini / OpenRouter / Ollama + provider chain).

One call carries ~25 reviews identified only by a short index. A response with
missing or invalid entries re-sends only those entries (splitting the batch in
half when nothing came back), so one bad item never costs a whole batch twice.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.reporting.llm.base import BaseLLMProvider, LLMError
from app.reporting.llm.factory import get_provider_chain
from app.sentiment import ASPECT_LABELS, LABELS
from app.sentiment.sources import ReviewInput

_log = get_logger("sentiment.llm")

_PROMPTS = Path(__file__).parent / "prompts"
_MAX_SPLIT_DEPTH = 4
_MAX_POINTS, _MAX_ASPECTS, _MAX_PHRASE = 3, 4, 80

RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "i": {"type": "integer"},
                    "s": {"type": "string", "enum": list(LABELS)},
                    "c": {"type": "number"},
                    "p": {"type": "array", "items": {"type": "string"}},
                    "n": {"type": "array", "items": {"type": "string"}},
                    "a": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "aspect": {"type": "string"},
                                "sentiment": {"type": "string", "enum": list(ASPECT_LABELS)},
                            },
                            "required": ["aspect", "sentiment"],
                        },
                    },
                },
                "required": ["i", "s"],
            },
        },
    },
    "required": ["results"],
}


def load_prompt(name: str) -> str:
    return (_PROMPTS / name).read_text(encoding="utf-8")


def sentiment_provider_chain() -> list[BaseLLMProvider]:
    """Configured sentiment provider first, then OpenRouter as automatic
    backup (same rules as reports). Empty = no LLM configured."""
    return get_provider_chain(settings.sentiment_llm_provider or None)


class ProvidersExhausted(Exception):
    """Every provider in the chain failed for a call (outage / quota)."""


# ── rate limiting ────────────────────────────────────────────────────────

class RateLimiter:
    """Requests-per-minute per provider. Celery mode: a Redis fixed window
    shared by every sentiment worker, so total traffic stays under the
    provider's limit however many jobs run. Inline mode (or Redis down): an
    in-process sliding window."""

    def __init__(self, rpm: int | None = None, *, use_redis: bool | None = None) -> None:
        self.rpm = max(1, rpm or settings.sentiment_llm_rpm)
        self.use_redis = settings.job_executor == "celery" if use_redis is None else use_redis
        self._local: dict[str, deque] = {}
        self._lock = asyncio.Lock()

    async def acquire(self, provider: str) -> None:
        if self.use_redis:
            try:
                await self._acquire_redis(provider)
                return
            except Exception as exc:  # Redis hiccup: never block LLM work on it
                _log.warning("event=rate_limiter_redis_unavailable error=%s", exc)
                self.use_redis = False
        await self._acquire_local(provider)

    async def _acquire_redis(self, provider: str) -> None:
        # Reuses the per-event-loop Redis client the platform locks already use.
        from app.orchestrator.platform_locks import _get_redis  # noqa: PLC0415

        client = _get_redis()
        while True:
            window = int(time.time() // 60)
            key = f"sentiment:llm_rpm:{provider}:{window}"
            count = await client.incr(key)
            if count == 1:
                await client.expire(key, 70)
            if count <= self.rpm:
                return
            await asyncio.sleep(60 - (time.time() % 60) + 0.05)

    async def _acquire_local(self, provider: str) -> None:
        while True:
            async with self._lock:
                now = time.monotonic()
                q = self._local.setdefault(provider, deque())
                while q and now - q[0] >= 60:
                    q.popleft()
                if len(q) < self.rpm:
                    q.append(now)
                    return
                wait = 60 - (now - q[0]) + 0.05
            await asyncio.sleep(wait)


# ── prompt / response ────────────────────────────────────────────────────

def build_prompt(items: list[ReviewInput]) -> str:
    rows = []
    for i, it in enumerate(items):
        row: dict[str, Any] = {"i": i, "t": it.text}
        if it.rating_display:
            row["r"] = it.rating_display
        rows.append(json.dumps(row, ensure_ascii=False))
    return load_prompt("review_batch.txt").replace("{{ITEMS}}", "\n".join(rows))


def _phrases(value, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for v in value:
        if isinstance(v, str) and v.strip():
            p = v.strip()[:_MAX_PHRASE]
            if p.lower() not in (o.lower() for o in out):
                out.append(p)
        if len(out) >= limit:
            break
    return out


def _aspects(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    out: list[dict] = []
    for a in value:
        if not isinstance(a, dict):
            continue
        name, s = a.get("aspect"), a.get("sentiment")
        if isinstance(name, str) and name.strip() and s in ASPECT_LABELS:
            out.append({"aspect": name.strip().lower()[:40], "sentiment": s})
        if len(out) >= _MAX_ASPECTS:
            break
    return out


def parse_results(raw: Any, n: int) -> dict[int, dict]:
    """Valid entries by index; anything malformed or out of range is dropped
    (and re-sent by the caller)."""
    results = raw.get("results") if isinstance(raw, dict) else None
    if not isinstance(results, list):
        return {}
    out: dict[int, dict] = {}
    for r in results:
        if not isinstance(r, dict):
            continue
        try:
            i = int(r.get("i"))
        except (TypeError, ValueError):
            continue
        s = r.get("s")
        if not (0 <= i < n) or i in out or s not in LABELS:
            continue
        try:
            c = min(1.0, max(0.0, float(r.get("c"))))
        except (TypeError, ValueError):
            c = None
        out[i] = {
            "sentiment": s, "confidence": c,
            "positives": _phrases(r.get("p"), _MAX_POINTS),
            "negatives": _phrases(r.get("n"), _MAX_POINTS),
            "aspects": _aspects(r.get("a")),
        }
    return out


def rating_text_conflict(rating_norm: float | None, sentiment: str) -> bool:
    if rating_norm is None:
        return False
    return (rating_norm >= 0.8 and sentiment == "negative") or (rating_norm <= 0.4 and sentiment == "positive")


# ── classifier ───────────────────────────────────────────────────────────

@dataclass
class BatchOutcome:
    results: dict[str, dict] = field(default_factory=dict)   # source_id -> result
    errors: dict[str, str] = field(default_factory=dict)     # source_id -> reason
    exhausted: bool = False                                  # provider outage / quota hit
    calls: int = 0
    est_tokens_in: int = 0
    est_tokens_out: int = 0


class BatchClassifier:
    def __init__(self, chain: list[BaseLLMProvider], limiter: RateLimiter | None = None,
                 *, batch_size: int | None = None, concurrency: int | None = None) -> None:
        self.chain = chain
        self.limiter = limiter or RateLimiter()
        self.batch_size = max(1, batch_size or settings.sentiment_batch_size)
        self._sem = asyncio.Semaphore(max(1, concurrency or settings.sentiment_llm_concurrency))

    async def generate(self, prompt: str, schema: dict) -> tuple[BaseLLMProvider, dict]:
        """One structured call through the chain (rate-limited, bounded)."""
        last: Exception | None = None
        async with self._sem:
            for provider in self.chain:
                await self.limiter.acquire(provider.name)
                try:
                    return provider, await provider.generate_structured(prompt, schema)
                except LLMError as exc:
                    last = exc
                    _log.warning("event=sentiment_llm_failed provider=%s error=%s", provider.name, str(exc)[:200])
        raise ProvidersExhausted(str(last) if last else "no LLM provider configured")

    async def classify(self, items: list[ReviewInput]) -> BatchOutcome:
        out = BatchOutcome()
        batches = [items[i:i + self.batch_size] for i in range(0, len(items), self.batch_size)]
        await asyncio.gather(*(self._run(b, 0, out) for b in batches))
        return out

    async def _run(self, items: list[ReviewInput], depth: int, out: BatchOutcome) -> None:
        if out.exhausted or not items:
            return
        prompt = build_prompt(items)
        try:
            provider, raw = await self.generate(prompt, RESPONSE_SCHEMA)
        except ProvidersExhausted as exc:
            # Leave these items unwritten: the job stops and they are retried later.
            out.exhausted = True
            _log.warning("event=sentiment_providers_exhausted items=%d error=%s", len(items), str(exc)[:200])
            return
        out.calls += 1
        out.est_tokens_in += len(prompt) // 4
        out.est_tokens_out += len(json.dumps(raw, ensure_ascii=False)) // 4
        parsed = parse_results(raw, len(items))
        model = getattr(provider, "model", None)
        for i, res in parsed.items():
            it = items[i]
            out.results[it.source_id] = {**res, "provider": provider.name, "model": model,
                                         "rating_text_conflict": rating_text_conflict(it.rating_norm, res["sentiment"])}
        missing = [it for i, it in enumerate(items) if i not in parsed]
        if not missing:
            return
        if len(items) == 1 or depth >= _MAX_SPLIT_DEPTH:
            for it in missing:
                out.errors[it.source_id] = "invalid or missing LLM result"
            return
        if len(missing) == len(items):
            mid = len(items) // 2
            await asyncio.gather(self._run(items[:mid], depth + 1, out), self._run(items[mid:], depth + 1, out))
        else:
            await self._run(missing, depth + 1, out)
