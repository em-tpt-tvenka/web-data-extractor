"""MongoDB access for LLM sentiment. Writes only its own collections:

- ``review_llm_sentiments``       one doc per review/comment (``_id`` = source doc ``_id``)
- ``sentiment_jobs``              one doc per scrape job (``_id`` = scrape job_id)
- ``product_sentiment_summaries`` one doc per ``platform:product_id``

Scraped collections (``reviews``, ``*_comments``, ``jobs``) are only read; the
one thing added to them is an index on ``last_collection_run_id`` (the scrape
job id every upsert stamps), which scopes a job's reviews.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pymongo import ASCENDING, UpdateOne

from app.core.logging import get_logger
from app.sentiment.sources import REVIEWS, source_collections
from app.storage.database import get_db

_log = get_logger("sentiment.repository")

REVIEW_LLM_SENTIMENTS = "review_llm_sentiments"
SENTIMENT_JOBS = "sentiment_jobs"
PRODUCT_SENTIMENT_SUMMARIES = "product_sentiment_summaries"

_BULK_CHUNK = 500
_HISTORY_KEEP = 5
_PRODUCT_RESULTS_CAP = 20_000

_INDEXES = {
    REVIEW_LLM_SENTIMENTS: [
        ([("input_hash", ASCENDING)], {"name": "input_hash"}),
        ([("platform", ASCENDING), ("product_id", ASCENDING)], {"name": "platform_product"}),
        ([("tenant_id", ASCENDING), ("project_id", ASCENDING)], {"name": "tenant_project"}),
        ([("last_job_id", ASCENDING)], {"name": "last_job_id"}),
        ([("product_key", ASCENDING)], {"name": "product_key"}),
    ],
    SENTIMENT_JOBS: [
        ([("status", ASCENDING), ("next_retry_at", ASCENDING)], {"name": "status_retry"}),
        ([("updated_at", ASCENDING)], {"name": "updated_at"}),
    ],
}


def now() -> datetime:
    return datetime.now(timezone.utc)


class SentimentRepository:
    _indexed: set[int] = set()

    @property
    def _db(self):
        return get_db()

    async def ensure_indexes(self) -> None:
        db = self._db
        key = id(db.client)
        if key in self._indexed:
            return
        specs = dict(_INDEXES)
        for col in source_collections():
            specs[col] = [([("last_collection_run_id", ASCENDING)], {"name": "last_collection_run"})]
        for col, items in specs.items():
            for keys, opts in items:
                try:
                    await db[col].create_index(keys, **opts)
                except Exception as exc:  # never block the job on an index
                    _log.warning("event=sentiment_index_skipped collection=%s index=%s error=%s",
                                 col, opts.get("name"), str(exc)[:200])
        self._indexed.add(key)

    # ── scrape job (read-only) ──────────────────────────────────────────

    async def get_scrape_job(self, job_id: str) -> dict | None:
        return await self._db.jobs.find_one(
            {"job_id": job_id}, {"_id": 0, "job_id": 1, "platform": 1, "status": 1, "finished_at": 1})

    async def recent_finished_scrape_jobs(self, since: datetime, statuses: list[str], limit: int) -> list[dict]:
        cursor = self._db.jobs.find(
            {"status": {"$in": statuses}, "finished_at": {"$gte": since}},
            {"_id": 0, "job_id": 1}).sort("finished_at", -1).limit(limit)
        return [d async for d in cursor]

    # ── sentiment job status ────────────────────────────────────────────

    async def get_job(self, job_id: str) -> dict | None:
        return await self._db[SENTIMENT_JOBS].find_one({"_id": job_id})

    async def existing_job_ids(self, job_ids: list[str]) -> set[str]:
        if not job_ids:
            return set()
        cursor = self._db[SENTIMENT_JOBS].find({"_id": {"$in": job_ids}}, {"_id": 1})
        return {d["_id"] async for d in cursor}

    async def start_job(self, job_id: str, *, platform: str | None, collections: list[str],
                        continuation: bool, force: bool) -> dict:
        """Create the job doc if missing and mark it processing. A fresh run
        (not a continuation) resets the cursor and counters and counts an attempt."""
        t = now()
        col = self._db[SENTIMENT_JOBS]
        await col.update_one({"_id": job_id}, {"$setOnInsert": {
            "parent_job_id": job_id, "created_at": t, "attempts": 0, "history": []}}, upsert=True)
        update: dict[str, Any] = {"$set": {"status": "processing", "updated_at": t, "platform": platform,
                                           "collections": collections, "next_retry_at": None, "error": None}}
        if not continuation:
            update["$set"].update({
                "started_at": t, "finished_at": None, "force": force,
                "cursor": {"collection": collections[0] if collections else None, "last_id": None},
                "counts": {k: 0 for k in ("selected", "unchanged", "rule_based", "cache_hits",
                                          "llm_ok", "llm_failed")},
                "llm": {"calls": 0, "est_tokens_in": 0, "est_tokens_out": 0},
            })
            update["$inc"] = {"attempts": 1}
        await col.update_one({"_id": job_id}, update)
        return await col.find_one({"_id": job_id})

    async def update_job(self, job_id: str, *, set_fields: dict | None = None,
                         inc: dict | None = None, history: dict | None = None) -> None:
        update: dict[str, Any] = {"$set": {**(set_fields or {}), "updated_at": now()}}
        if inc:
            update["$inc"] = inc
        if history:
            update["$push"] = {"history": {"$each": [history], "$slice": -20}}
        await self._db[SENTIMENT_JOBS].update_one({"_id": job_id}, update)

    async def jobs_due_for_retry(self, max_attempts: int, limit: int) -> list[str]:
        cursor = self._db[SENTIMENT_JOBS].find(
            {"status": {"$in": ["failed", "partially_completed"]}, "next_retry_at": {"$ne": None, "$lte": now()},
             "attempts": {"$lt": max_attempts}}, {"_id": 1}).limit(limit)
        return [d["_id"] async for d in cursor]

    async def stale_processing_jobs(self, older_than: datetime, limit: int) -> list[str]:
        cursor = self._db[SENTIMENT_JOBS].find(
            {"status": "processing", "updated_at": {"$lt": older_than}}, {"_id": 1}).limit(limit)
        return [d["_id"] async for d in cursor]

    # ── source docs ─────────────────────────────────────────────────────

    async def source_page(self, collection: str, job_id: str, after_id: Any, limit: int,
                          projection: dict) -> list[dict]:
        query: dict[str, Any] = {"last_collection_run_id": job_id}
        if after_id is not None:
            query["_id"] = {"$gt": after_id}
        cursor = self._db[collection].find(query, projection).sort("_id", ASCENDING).limit(limit)
        return [d async for d in cursor]

    # ── results ─────────────────────────────────────────────────────────

    async def existing(self, source_ids: list[str]) -> dict[str, dict]:
        if not source_ids:
            return {}
        cursor = self._db[REVIEW_LLM_SENTIMENTS].find(
            {"_id": {"$in": source_ids}},
            {"input_hash": 1, "status": 1, "attempts": 1, "sentiment": 1, "processed_at": 1, "method": 1})
        return {d["_id"]: d async for d in cursor}

    async def cached_by_hash(self, hashes: list[str]) -> dict[str, dict]:
        """An earlier LLM answer for the exact same input (same text + rating
        + prompt version), e.g. the many identical "Good product" reviews."""
        if not hashes:
            return {}
        cursor = self._db[REVIEW_LLM_SENTIMENTS].find(
            {"input_hash": {"$in": hashes}, "status": "ok", "method": "llm"},
            {"input_hash": 1, "sentiment": 1, "confidence": 1, "positives": 1, "negatives": 1,
             "aspects": 1, "provider": 1, "model": 1})
        out: dict[str, dict] = {}
        async for d in cursor:
            out.setdefault(d["input_hash"], d)
        return out

    async def upsert_results(self, rows: list[dict], previous: dict[str, dict]) -> int:
        """``rows`` are full result docs keyed by ``_id``. A changed result
        pushes the previous label into ``history`` (last 5 kept)."""
        if not rows:
            return 0
        t = now()
        written = 0
        for i in range(0, len(rows), _BULK_CHUNK):
            ops = []
            for row in rows[i:i + _BULK_CHUNK]:
                row = dict(row)
                _id = row.pop("_id")
                inc_attempts = row.pop("_inc_attempts", 0)
                update: dict[str, Any] = {"$set": row, "$setOnInsert": {"first_processed_at": t}}
                if inc_attempts:
                    update["$inc"] = {"attempts": inc_attempts}
                prev = previous.get(_id)
                if prev and prev.get("status") == "ok" and prev.get("input_hash") != row.get("input_hash"):
                    update["$push"] = {"history": {"$each": [{
                        "sentiment": prev.get("sentiment"), "method": prev.get("method"),
                        "input_hash": prev.get("input_hash"), "processed_at": prev.get("processed_at"),
                    }], "$slice": -_HISTORY_KEEP}}
                ops.append(UpdateOne({"_id": _id}, update, upsert=True))
            res = await self._db[REVIEW_LLM_SENTIMENTS].bulk_write(ops, ordered=False)
            written += (res.upserted_count or 0) + (res.modified_count or 0)
        return written

    async def touched_products(self, job_id: str) -> list[str]:
        return [k for k in await self._db[REVIEW_LLM_SENTIMENTS].distinct(
            "product_key", {"last_job_id": job_id}) if k]

    async def product_results(self, product_key: str) -> list[dict]:
        cursor = self._db[REVIEW_LLM_SENTIMENTS].find(
            {"product_key": product_key, "status": "ok"},
            {"_id": 0, "input_hash": 1, "sentiment": 1, "positives": 1, "negatives": 1, "aspects": 1}
        ).limit(_PRODUCT_RESULTS_CAP)
        return [d async for d in cursor]

    async def get_product_summary(self, product_key: str) -> dict | None:
        return await self._db[PRODUCT_SENTIMENT_SUMMARIES].find_one({"_id": product_key})

    async def upsert_product_summary(self, doc: dict) -> None:
        doc = dict(doc)
        _id = doc.pop("_id")
        await self._db[PRODUCT_SENTIMENT_SUMMARIES].update_one(
            {"_id": _id}, {"$set": doc, "$setOnInsert": {"created_at": now()}}, upsert=True)

    # ── reporting ───────────────────────────────────────────────────────

    async def labels_for_scope(self, *, tenant_id: str | None, project_id: str | None,
                               platforms: list[str] | None) -> tuple[dict[str, str], str]:
        """LLM labels for ``reviews`` docs in a report's scope, keyed by the
        review doc's ``_id``, plus a change marker for summary-cache keys."""
        query: dict[str, Any] = {"source_collection": REVIEWS, "status": "ok",
                                 "sentiment": {"$ne": "unclassified"}}
        if tenant_id is not None:
            query["tenant_id"] = tenant_id
        if project_id is not None:
            query["project_id"] = project_id
        if platforms:
            query["platform"] = {"$in": list(platforms)}
        labels: dict[str, str] = {}
        latest = ""
        cursor = self._db[REVIEW_LLM_SENTIMENTS].find(query, {"sentiment": 1, "processed_at": 1})
        async for d in cursor:
            labels[d["_id"]] = d["sentiment"]
            ts = d.get("processed_at")
            ts = ts.isoformat() if isinstance(ts, datetime) else str(ts or "")
            if ts > latest:
                latest = ts
        return labels, f"{len(labels)}@{latest}"
