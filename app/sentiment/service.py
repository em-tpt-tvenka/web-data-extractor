"""The sentiment job pipeline for one scrape job.

Per page of source docs (500): normalize -> skip unchanged (same input_hash
already stored) -> rules (no text) -> cache (same input analysed elsewhere)
-> LLM batches -> bulk upsert -> checkpoint the cursor. A run stops after
``sentiment_task_budget_seconds`` and is continued by a fresh task from the
saved cursor, so tasks stay short and a crash redoes at most one page.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import time
from collections import Counter
from datetime import timedelta
from typing import Any, AsyncIterator, Callable

from app.core.config import settings
from app.core.logging import get_logger
from app.sentiment import PROMPT_VERSION
from app.sentiment.llm_batch import (
    BatchClassifier, ProvidersExhausted, RateLimiter, load_prompt, sentiment_provider_chain,
)
from app.sentiment.repository import SentimentRepository, now
from app.sentiment.sources import (
    ReviewInput, collections_for_platform, normalize, projection, spec_for, triage,
)

_log = get_logger("sentiment.service")

SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "top_positives": {"type": "array", "items": {"type": "string"}},
        "top_negatives": {"type": "array", "items": {"type": "string"}},
        "insights": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary"],
}
_PRODUCT_SUMMARY_LIMIT = 200  # products summarised per job run


# ── job lock ─────────────────────────────────────────────────────────────

@contextlib.asynccontextmanager
async def redis_job_lock(job_id: str, ttl: int) -> AsyncIterator[bool]:
    """One run per scrape job at a time across workers (a scrape retry, a
    recovery redispatch and the sweeper may all enqueue the same job).
    Yields False if another worker holds it. Inline mode runs everything on
    one thread, so no lock is needed there."""
    if settings.job_executor != "celery":
        yield True
        return
    import uuid  # noqa: PLC0415

    from app.orchestrator.platform_locks import _RELEASE_IF_OWNER_SCRIPT, _get_redis  # noqa: PLC0415

    client = _get_redis()
    key, token = f"sentiment_lock:{job_id}", uuid.uuid4().hex
    acquired = bool(await client.set(key, token, nx=True, ex=ttl))
    try:
        yield acquired
    finally:
        if acquired:
            try:
                await client.eval(_RELEASE_IF_OWNER_SCRIPT, 1, key, token)
            except Exception:
                _log.exception("event=sentiment_lock_release_failed job_id=%s", job_id)


# ── service ──────────────────────────────────────────────────────────────

class SentimentService:
    def __init__(
        self,
        repo: SentimentRepository | None = None,
        classifier: BatchClassifier | None = None,
        *,
        lock: Callable[[str, int], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.repo = repo or SentimentRepository()
        self._classifier = classifier
        self._lock = lock or redis_job_lock
        self._clock = clock

    @property
    def classifier(self) -> BatchClassifier:
        if self._classifier is None:
            self._classifier = BatchClassifier(sentiment_provider_chain(), RateLimiter())
        return self._classifier

    async def process_job(self, job_id: str, *, continuation: bool = False, force: bool = False,
                          budget_seconds: float | None = None) -> dict:
        """Returns ``{"status": ..., "continue": bool}``. ``continue`` asks the
        caller to enqueue a continuation run (time budget reached)."""
        budget = float(budget_seconds or settings.sentiment_task_budget_seconds)
        async with self._lock(job_id, int(budget) + 600) as acquired:
            if not acquired:
                _log.info("event=sentiment_job_locked job_id=%s", job_id)
                return {"status": "locked", "continue": False}
            return await self._process(job_id, continuation=continuation, force=force, budget=budget)

    async def _process(self, job_id: str, *, continuation: bool, force: bool, budget: float) -> dict:
        await self.repo.ensure_indexes()
        started = self._clock()
        scrape_job = await self.repo.get_scrape_job(job_id)
        platform = (scrape_job or {}).get("platform")
        collections = collections_for_platform(platform)

        existing_job = await self.repo.get_job(job_id) if continuation else None
        if continuation and existing_job is None:
            continuation = False  # nothing to continue: start fresh
        sjob = await self.repo.start_job(job_id, platform=platform, collections=collections,
                                         continuation=continuation, force=force)
        force = bool(sjob.get("force"))

        if scrape_job is None or not collections:
            return await self._finish(job_id, "skipped", sjob,
                                      reason="scrape job not found" if scrape_job is None
                                      else f"no review collections for platform '{platform}'")
        if not self.classifier.chain:
            return await self._finish(job_id, "failed", sjob, reason="no LLM provider configured "
                                      "(set sentiment_llm_provider or llm_provider and its API key)",
                                      retry=False)

        cursor = sjob.get("cursor") or {}
        col_idx = collections.index(cursor["collection"]) if cursor.get("collection") in collections else 0
        last_id = cursor.get("last_id") if col_idx < len(collections) else None

        while col_idx < len(collections):
            collection = collections[col_idx]
            spec = spec_for(collection)
            page = await self.repo.source_page(collection, job_id, last_id, settings.sentiment_page_size,
                                               projection(spec))
            if not page:
                col_idx += 1
                last_id = None
                if col_idx < len(collections):
                    await self.repo.update_job(job_id, set_fields={
                        "cursor": {"collection": collections[col_idx], "last_id": None}})
                continue

            counts, llm, exhausted = await self._process_page(job_id, page, spec, force=force)
            inc = {f"counts.{k}": v for k, v in counts.items() if v}
            inc.update({f"llm.{k}": v for k, v in llm.items() if v})
            if exhausted:
                # Don't advance the cursor: the next run re-reads this page and
                # skips what was already saved (input_hash check).
                await self.repo.update_job(job_id, inc=inc or None)
                sjob = await self.repo.get_job(job_id) or sjob
                status = "partially_completed" if (sjob.get("counts") or {}).get("llm_ok") else "failed"
                return await self._finish(job_id, status, sjob,
                                          reason="LLM providers unavailable or quota exhausted", retry=True)
            last_id = page[-1]["_id"]
            await self.repo.update_job(job_id, inc=inc or None, set_fields={
                "cursor": {"collection": collection, "last_id": last_id}})

            if self._clock() - started >= budget:
                _log.info("event=sentiment_job_budget_reached job_id=%s collection=%s", job_id, collection)
                return {"status": "processing", "continue": True}

        if settings.sentiment_product_summary_enabled:
            try:
                await self._summarize_products(job_id)
            except ProvidersExhausted:
                _log.warning("event=sentiment_product_summary_skipped job_id=%s reason=providers_exhausted", job_id)
            except Exception:
                _log.exception("event=sentiment_product_summary_failed job_id=%s", job_id)

        sjob = await self.repo.get_job(job_id) or sjob
        counts = sjob.get("counts") or {}
        if counts.get("llm_failed"):
            return await self._finish(job_id, "partially_completed", sjob,
                                      reason=f"{counts['llm_failed']} reviews failed LLM validation", retry=True)
        return await self._finish(job_id, "completed", sjob)

    async def _process_page(self, job_id: str, page: list[dict], spec, *, force: bool):
        counts = Counter()
        inputs = [inp for d in page if (inp := normalize(d, spec, settings.sentiment_max_text_chars))]
        counts["selected"] += len(inputs)
        previous = await self.repo.existing([i.source_id for i in inputs])

        todo: list[ReviewInput] = []
        for inp in inputs:
            prev = previous.get(inp.source_id)
            if (not force and prev and prev.get("input_hash") == inp.input_hash
                    and (prev.get("status") == "ok" or (prev.get("attempts") or 0) >= settings.sentiment_max_attempts)):
                counts["unchanged"] += 1
            else:
                todo.append(inp)

        rows: list[dict] = []
        need_llm: list[ReviewInput] = []
        for inp in todo:
            rule = triage(inp)
            if rule is None:
                need_llm.append(inp)
            else:
                rows.append(self._row(inp, job_id, rule))
                counts["rule_based"] += 1

        cache = {} if force else await self.repo.cached_by_hash(sorted({i.input_hash for i in need_llm}))
        # One LLM answer per distinct input in this page; duplicates reuse it.
        by_hash: dict[str, list[ReviewInput]] = {}
        for inp in need_llm:
            hit = cache.get(inp.input_hash)
            if hit:
                rows.append(self._row(inp, job_id, {**_result_fields(hit), "method": "cache"}))
                counts["cache_hits"] += 1
            else:
                by_hash.setdefault(inp.input_hash, []).append(inp)

        llm = Counter()
        exhausted = False
        if by_hash:
            reps = [group[0] for group in by_hash.values()]
            outcome = await self.classifier.classify(reps)
            exhausted = outcome.exhausted
            llm.update({"calls": outcome.calls, "est_tokens_in": outcome.est_tokens_in,
                        "est_tokens_out": outcome.est_tokens_out})
            for rep in reps:
                group = by_hash[rep.input_hash]
                res = outcome.results.get(rep.source_id)
                err = outcome.errors.get(rep.source_id)
                for n, inp in enumerate(group):
                    if res is not None:
                        rows.append(self._row(inp, job_id, {**res, "method": "llm" if n == 0 else "cache"}))
                        counts["llm_ok" if n == 0 else "cache_hits"] += 1
                    elif err is not None:
                        rows.append(self._failed_row(inp, job_id, err))
                        counts["llm_failed"] += 1
                    # neither: providers exhausted before this item -> left for the retry

        await self.repo.upsert_results(rows, previous)
        return counts, llm, exhausted

    @staticmethod
    def _base(inp: ReviewInput, job_id: str) -> dict:
        return {
            "_id": inp.source_id, "source_collection": inp.collection, "platform": inp.platform,
            "product_id": inp.product_id, "product_key": inp.product_key, "parent_id": inp.parent_id,
            "review_id": inp.review_id, "tenant_id": inp.tenant_id, "project_id": inp.project_id,
            "language": inp.language, "input_hash": inp.input_hash, "rating_raw": inp.rating_raw,
            "rating_norm": inp.rating_norm, "prompt_version": PROMPT_VERSION, "last_job_id": job_id,
            "processed_at": now(),
        }

    def _row(self, inp: ReviewInput, job_id: str, res: dict) -> dict:
        return {
            **self._base(inp, job_id), "status": "ok", "error": None,
            "sentiment": res["sentiment"], "confidence": res.get("confidence"), "method": res["method"],
            "positives": res.get("positives") or [], "negatives": res.get("negatives") or [],
            "aspects": res.get("aspects") or [],
            "rating_text_conflict": bool(res.get("rating_text_conflict")),
            "provider": res.get("provider"), "model": res.get("model"),
        }

    def _failed_row(self, inp: ReviewInput, job_id: str, error: str) -> dict:
        return {**self._base(inp, job_id), "status": "failed", "error": error, "_inc_attempts": 1}

    async def _finish(self, job_id: str, status: str, sjob: dict, *, reason: str | None = None,
                      retry: bool = False) -> dict:
        attempts = sjob.get("attempts") or 1
        next_retry = None
        if retry and attempts < settings.sentiment_max_attempts:
            next_retry = now() + timedelta(seconds=settings.sentiment_retry_base_seconds * (2 ** (attempts - 1)))
        await self.repo.update_job(job_id, set_fields={
            "status": status, "error": reason, "next_retry_at": next_retry,
            "finished_at": now() if status != "processing" else None,
        }, history={"at": now(), "status": status, "attempt": attempts, "reason": reason,
                    "counts": sjob.get("counts")})
        log = _log.warning if status in ("failed", "partially_completed") else _log.info
        log("event=sentiment_job_finished job_id=%s status=%s attempt=%d reason=%s next_retry_at=%s",
            job_id, status, attempts, reason, next_retry)
        return {"status": status, "continue": False}

    # ── product summaries ───────────────────────────────────────────────

    async def _summarize_products(self, job_id: str) -> None:
        keys = await self.repo.touched_products(job_id)
        for key in keys[:_PRODUCT_SUMMARY_LIMIT]:
            rows = await self.repo.product_results(key)
            if not rows:
                continue
            signature = hashlib.sha256("|".join(sorted(
                f"{r.get('input_hash')}:{r.get('sentiment')}" for r in rows)).encode()).hexdigest()
            prev = await self.repo.get_product_summary(key)
            if prev and prev.get("input_signature") == signature and prev.get("llm_status") == "ok":
                continue
            stats = product_stats(rows)
            doc = {"_id": key, "platform": key.split(":", 1)[0], "product_id": key.split(":", 1)[1],
                   **stats, "input_signature": signature, "generated_at": now(), "last_job_id": job_id,
                   "summary": None, "insights": [], "llm_status": "skipped", "model": None}
            if stats["classified"] >= 3:
                doc.update(await self._llm_product_summary(key, stats))
            await self.repo.upsert_product_summary(doc)

    async def _llm_product_summary(self, key: str, stats: dict) -> dict:
        data = {k: stats[k] for k in ("counts", "net_sentiment", "top_positive_points",
                                      "top_negative_points", "aspects")}
        prompt = (load_prompt("product_summary.txt").replace("{{PRODUCT}}", key)
                  .replace("{{DATA}}", json.dumps(data, ensure_ascii=False)))
        try:
            provider, raw = await self.classifier.generate(prompt, SUMMARY_SCHEMA)
        except ProvidersExhausted:
            raise
        except Exception as exc:
            _log.warning("event=sentiment_product_summary_llm_failed product=%s error=%s", key, exc)
            return {"llm_status": "failed"}
        summary = raw.get("summary") if isinstance(raw, dict) else None
        if not isinstance(summary, str) or not summary.strip():
            return {"llm_status": "failed"}

        def strs(v, n):
            return [s.strip()[:120] for s in v if isinstance(s, str) and s.strip()][:n] if isinstance(v, list) else []

        return {"summary": summary.strip()[:1500], "top_positives": strs(raw.get("top_positives"), 5),
                "top_negatives": strs(raw.get("top_negatives"), 5), "insights": strs(raw.get("insights"), 4),
                "llm_status": "ok", "provider": provider.name, "model": getattr(provider, "model", None)}


def _result_fields(doc: dict) -> dict:
    return {k: doc.get(k) for k in ("sentiment", "confidence", "positives", "negatives", "aspects",
                                    "provider", "model")}


def product_stats(rows: list[dict]) -> dict:
    """Deterministic aggregates (always stored, LLM or not). Net sentiment
    uses the same definition as the reports: positive% - negative% of
    classified reviews."""
    counts = Counter(r.get("sentiment") for r in rows)
    classified = sum(counts[k] for k in ("positive", "negative", "neutral", "mixed"))
    net = round((counts["positive"] - counts["negative"]) / classified * 100, 1) if classified else None
    pos = Counter(p.lower() for r in rows for p in r.get("positives") or [])
    neg = Counter(p.lower() for r in rows for p in r.get("negatives") or [])
    aspects: dict[str, Counter] = {}
    for r in rows:
        for a in r.get("aspects") or []:
            aspects.setdefault(a.get("aspect"), Counter())[a.get("sentiment")] += 1
    top_aspects = sorted(aspects.items(), key=lambda kv: -sum(kv[1].values()))[:10]
    return {
        "counts": {k: counts[k] for k in ("positive", "negative", "neutral", "mixed", "unclassified")},
        "classified": classified, "total": len(rows), "net_sentiment": net,
        "top_positive_points": [{"point": p, "count": c} for p, c in pos.most_common(10)],
        "top_negative_points": [{"point": p, "count": c} for p, c in neg.most_common(10)],
        "aspects": [{"aspect": a, **dict(c)} for a, c in top_aspects],
    }
