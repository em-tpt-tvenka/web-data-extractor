

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

from app.core.logging import get_logger
from app.platforms.base import PlatformAdapter, ScrapeResult
from app.processing import normalizer
from app.schemas.record import SocialMentionRecord
from app.schemas.scraping import ScrapeJobRequest

_log = get_logger("incremental_store")


def _now() -> datetime:
    return datetime.now(timezone.utc)


class IncrementalStore:
    def __init__(
        self,
        adapter: PlatformAdapter,
        request: ScrapeJobRequest,
        run_id: str,
        *,
        db,
        records_repo,
        collections_repo,
        assign_identity: Callable[[list[SocialMentionRecord], ScrapeJobRequest], Awaitable[None]],
        batch_size: int = 500,
        resume_hours: float = 24.0,
        queue_maxsize: int = 50,
        job_repo=None,
        heartbeat_min_interval_seconds: float = 15.0,
    ) -> None:
        self.adapter, self.request, self.run_id = adapter, request, run_id
        self.db = db
        self.records_repo, self.collections_repo = records_repo, collections_repo
        self.assign_identity = assign_identity
        self.batch_size = max(1, batch_size)
        self.resume_hours = resume_hours
        self.flushed: set[str] = set()  # source_item_ids already written by this run
        # Keyed by the model's own product_id, not id(model) -- a memory
        # address CPython can reuse once the original dict is garbage-collected.
        self.mapped: dict[str, list[SocialMentionRecord]] = {}
        self.unique_stored: dict[str, int] = {}  # product_id -> review docs in MongoDB
        self.write_errors: list[str] = []
        self.batches_written = 0
        # Bounded so a slow/down MongoDB backpressures scraping (product_scraped
        # awaits a full queue) instead of letting memory grow without limit.
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=max(1, queue_maxsize))
        self._writer: asyncio.Task | None = None
        # Liveness signal for app.orchestrator.recovery's stuck-job watchdog --
        # updated here (one per-product hook already called by every
        # incremental-capable platform engine) rather than threading a new
        # polling loop through each one individually. Throttled: a job with
        # many fast products shouldn't write a heartbeat on every single one.
        self._job_repo = job_repo
        self._heartbeat_min_interval = heartbeat_min_interval_seconds
        self._last_heartbeat: datetime | None = None

    # ── lifecycle ───────────────────────────────────────────────────────

    async def start(self) -> None:
        await self.collections_repo.ensure_indexes()
        self._writer = asyncio.create_task(self._write_loop())

    async def close(self) -> dict:
        """Flush everything queued and stop the writer."""
        if self._writer is not None:
            await self._queue.put(None)
            await self._writer
            self._writer = None
        return {"products_flushed": len(self.flushed), "batches_written": self.batches_written,
                "unique_reviews_stored": sum(self.unique_stored.values()),
                "write_errors": self.write_errors[:20]}

    # ── engine hook: resume ─────────────────────────────────────────────

    async def product_completed(self, platform: str, product_id: str, signature: str | None = None) -> bool:
        """True when ``product_id`` was finished recently (within
        resume_hours). With ``signature`` (a hash of the job's collection
        settings, see FlipkartEngine.resume_signature), only a run with the
        SAME settings counts: the products collection alone cannot tell
        whether a different review sort/window/price filter was used."""
        if signature is not None:
            doc = await self.db["resume_state"].find_one(
                {"_id": f"{platform}:{product_id}:{signature}"}, {"last_seen_at": 1})
        else:
            doc = await self.db["products"].find_one({"_id": f"{platform}:{product_id}"}, {"last_seen_at": 1})
        if not doc or not doc.get("last_seen_at"):
            return False
        try:
            seen = datetime.fromisoformat(str(doc["last_seen_at"]))
        except ValueError:
            return False
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        return _now() - seen <= timedelta(hours=self.resume_hours)

    async def mark_completed(self, platform: str, product_id: str, signature: str) -> None:
        """Record that ``product_id`` was finished under these settings
        (called by _flush once the product's data is written)."""
        await self.db["resume_state"].update_one(
            {"_id": f"{platform}:{product_id}:{signature}"},
            {"$set": {"platform": platform, "product_id": product_id, "signature": signature,
                      "last_seen_at": _now().isoformat()}},
            upsert=True)

    # ── engine hook: cross-run access-block cooldown ────────────────────
    # Platform-agnostic: any incremental-capable engine may call these when
    # it confirms a specific host (a seller's own subdomain, a regional
    # endpoint, ...) is CAPTCHA/access-blocked, so a job resumed or retried
    # minutes later doesn't immediately re-request a page that almost
    # certainly hasn't had time to clear yet -- distinct from an in-run,
    # in-memory "blocked this run" set (which resets every new engine
    # instance): this persists across process/run boundaries.

    async def host_recently_blocked(self, platform: str, host: str,
                                    cooldown_minutes: float | None = None) -> bool:
        from app.core.config import settings
        cooldown = cooldown_minutes if cooldown_minutes is not None else settings.access_block_cooldown_minutes
        doc = await self.db["access_blocks"].find_one(
            {"_id": f"{platform}:{host}"}, {"blocked_at": 1})
        if not doc or not doc.get("blocked_at"):
            return False
        try:
            seen = datetime.fromisoformat(str(doc["blocked_at"]))
        except ValueError:
            return False
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        return _now() - seen <= timedelta(minutes=cooldown)

    async def mark_host_blocked(self, platform: str, host: str) -> None:
        await self.db["access_blocks"].update_one(
            {"_id": f"{platform}:{host}"},
            {"$set": {"platform": platform, "host": host, "blocked_at": _now().isoformat()}},
            upsert=True)

    # ── engine hook: incremental storage ────────────────────────────────

    @staticmethod
    def _model_key(model: dict) -> str:
        pid = (
            model.get("product_id") or (model.get("product_details") or {}).get("product_id")
            or model.get("post_id") or model.get("video_id") or model.get("item_id")
        )
        if pid:
            return str(pid)
        # No social adapter opts into supports_incremental today (only
        # alibaba/amazon/bestbuy/samsung/walmart set it True; every other
        # adapter, including instagram/twitter/youtube, inherits
        # PlatformAdapter's False default), so this path isn't hit in
        # practice yet. Guarded anyway: id(model) keeps every model's key
        # unique within this one job run (self.mapped is never persisted
        # past it) instead of every product-id-less model silently
        # colliding under the literal string "None" if one ever does opt in.
        return f"anon:{id(model)}"

    async def product_scraped(self, platform: str, model: dict) -> None:
        records = await asyncio.to_thread(
            self.adapter.to_records, ScrapeResult(raw_products=[model]), self.request, self.run_id)
        self.mapped[self._model_key(model)] = records  # reused by the orchestrator instead of mapping twice
        await self._queue.put((platform, model, records))
        await self._maybe_heartbeat()

    async def _maybe_heartbeat(self) -> None:
        if self._job_repo is None:
            return
        now = _now()
        if (self._last_heartbeat is not None
                and (now - self._last_heartbeat).total_seconds() < self._heartbeat_min_interval):
            return
        self._last_heartbeat = now
        try:
            await self._job_repo.heartbeat(self.run_id)
        except Exception as exc:  # heartbeat is observability, never a reason to fail the scrape
            _log.warning("event=heartbeat_failed job_id=%s error=%s", self.run_id, exc)

    def records_for(self, models: list[dict]) -> tuple[list[SocialMentionRecord], list[dict]]:
        """Records already mapped for ``models``, and the models still to map."""
        done, todo = [], []
        for m in models:
            recs = self.mapped.get(self._model_key(m))
            if recs is None:
                todo.append(m)
            else:
                done.extend(recs)
        return done, todo

    async def _write_loop(self) -> None:
        pending: list[tuple[str, dict, list[SocialMentionRecord]]] = []
        pending_reviews = 0
        while True:
            item = await self._queue.get()
            if item is not None:
                pending.append(item)
                pending_reviews += sum(len(r.reviews or []) for r in item[2]) or 1
            if pending and (item is None or pending_reviews >= self.batch_size):
                await self._flush(pending)
                pending, pending_reviews = [], 0
            if item is None:
                return

    async def _flush(self, batch: list[tuple[str, dict, list[SocialMentionRecord]]]) -> None:
        records = [r for _, _, recs in batch for r in recs]
        try:
            await self.assign_identity(records, self.request)
            normalizer.finalize(records)
            # Dump .to_mongo() once and reuse it for both DB writes.
            record_dicts = [r.to_mongo() for r in records]
            await self.records_repo.upsert_many(record_dicts)
            await self.collections_repo.save_scraped_data(record_dicts)
        except Exception as exc:  # leave these for the end-of-run write; keep scraping
            msg = f"{exc.__class__.__name__}: {str(exc)[:200]}"
            self.write_errors.append(msg)
            _log.error("event=incremental_flush_failed products=%d error=%s", len(batch), msg)
            return
        self.batches_written += 1
        for platform, model, recs in batch:
            pid = self._model_key(model)
            self.flushed.update(r.source.source_item_id for r in recs)
            self.unique_stored[pid] = await self.db["reviews"].count_documents(
                {"platform": platform, "product_id": pid})
            if model.get("resume_signature"):
                try:
                    await self.mark_completed(platform, pid, model["resume_signature"])
                except Exception as exc:
                    _log.warning("event=resume_mark_failed product_id=%s error=%s", pid, exc)
        _log.info("event=incremental_flush products=%d reviews=%d batch=%d",
                  len(batch), sum(len(r.reviews or []) for r in records), self.batches_written)
