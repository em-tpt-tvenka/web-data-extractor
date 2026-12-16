from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from app.core.config import settings
from app.core.exceptions import JobCancelledError, ScrapingError
from app.core.logging import get_logger
from app.core.periods import report_scope_ids
from app.orchestrator import platform_locks, result_aggregator
from app.orchestrator.cancellation import clear_cancel_request, is_cancel_requested
from app.platforms.base import ScrapeResult
from app.platforms.categories import RECORD_TYPE_LISTING
from app.platforms.registry import get_adapter
from app.processing import normalizer, quality_checker
from app.reporting.services.review_sentiment_sync import sync_records as _sync_review_sentiments
from app.schemas.record import SocialMentionRecord
from app.schemas.scraping import JobStatus, Platform, ScrapeJobRequest
from app.storage.database import get_db
from app.storage.incremental import IncrementalStore
from app.storage.local_storage import LocalStorage
from app.storage.repositories.collections_repository import CollectionsRepository
from app.storage.repositories.job_repository import JobRepository
from app.storage.repositories.provisioning_repository import ProvisioningRepository
from app.storage.repositories.record_repository import RecordRepository

_log = get_logger("orchestrator")

def _now() -> datetime:
    return datetime.now(timezone.utc)

# Phrases a platform engine uses when it deliberately refused to send any
# request because doing so would only extend an active rate-limit block (e.g.
# Amazon's RateLimitCooldown/ThrottledError). Auto-retry must never fire for
# these -- it would do exactly the harm the error is raised to prevent.
_NON_RETRYABLE_MARKERS = (
    "to avoid extending", "rate-limited", "cooldown", "run again after",
    # The user closed the visible browser window: retrying would just reopen
    # it against their wishes (instagram.engine.BROWSER_CLOSED_MESSAGE).
    "browser window was closed",
    # Instagram account checkpoint (risky email, suspended...): a retry lands
    # on the same page again (instagram.engine.CHECKPOINT_MARKER).
    "account checkpoint",
)


def _is_non_retryable(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in _NON_RETRYABLE_MARKERS)


class _JobCancelled(Exception):
    """Internal control-flow signal only -- raised at a safe processing
    boundary when cancellation was requested, caught in run_job before the
    normal retry/backoff handling ever sees it."""


class Orchestrator:
    def __init__(self) -> None:
        self.jobs = JobRepository()
        self.records = RecordRepository()
        self.local = LocalStorage()
        self.provisioning = ProvisioningRepository()
        self.collections = CollectionsRepository()

    async def _safe_mark_status(self, job_id: str, status: JobStatus, **extra) -> None:
        """mark_status that never raises. A status *write* can fail for the
        same transient reason (e.g. a DB outage) that triggered this call in
        the first place; letting that escape would crash the retry loop
        itself and silently orphan the job at whatever status it last
        reached -- exactly the bug this guards against.

        A terminal write (completed/failed) is nobody else's responsibility
        to retry -- once run_job's own loop gives up, this is the last chance
        to record the outcome -- so it gets its own short retry-with-backoff
        before being logged and dropped."""
        attempts = 5 if status in (JobStatus.completed, JobStatus.failed) else 1
        wait = 5.0
        for attempt in range(1, attempts + 1):
            try:
                await self.jobs.mark_status(job_id, status, **extra)
                return
            except Exception:
                if attempt >= attempts:
                    _log.exception("event=mark_status_failed job_id=%s status=%s attempts=%d",
                                   job_id, status.value, attempts)
                    return
                _log.warning("event=mark_status_retry job_id=%s status=%s attempt=%d/%d wait=%.0fs",
                            job_id, status.value, attempt, attempts, wait)
                await asyncio.sleep(wait)
                wait = min(wait * 2, 60.0)

    async def run_job(self, job_id: str) -> None:
        try:
            job = await self.jobs.get(job_id)
        except Exception as exc:
            # A transient read failure here (e.g. a DB outage) must not skip
            # the job outright -- fall through into the retry loop below,
            # which will re-fetch and handle it the same way any other
            # transient failure is handled.
            _log.warning("event=job_lookup_failed job_id=%s error=%s", job_id, exc)
            job = "unknown"
        if job is None:
            _log.warning("event=job_missing job_id=%s", job_id)
            return

        await self._safe_mark_status(job_id, JobStatus.running, started_at=_now())

        max_attempts = 1 + max(0, settings.job_auto_retry_max)
        retry_history: list[dict] = []
        for attempt in range(1, max_attempts + 1):
            # Checked between every retry attempt, including before the
            # first -- a safe boundary since no work for this attempt has
            # started yet.
            if await is_cancel_requested(job_id):
                await clear_cancel_request(job_id)
                _log.info("event=job_cancelled job_id=%s attempt=%d/%d", job_id, attempt, max_attempts)
                await self._safe_mark_status(job_id, JobStatus.cancelled, finished_at=_now(),
                                             error="cancelled by request")
                return
            try:
                await self._run_job_once(job_id)
                return
            except (_JobCancelled, JobCancelledError):
                await clear_cancel_request(job_id)
                _log.info("event=job_cancelled job_id=%s attempt=%d/%d", job_id, attempt, max_attempts)
                await self._safe_mark_status(job_id, JobStatus.cancelled, finished_at=_now(),
                                             error="cancelled by request")
                return
            except Exception as exc:
                _log.exception("event=job_attempt_failed job_id=%s attempt=%d/%d", job_id, attempt, max_attempts)
                retry_history.append({"attempt": attempt, "error": str(exc)[:300]})
                non_retryable = _is_non_retryable(exc)
                if non_retryable or attempt >= max_attempts:
                    await self._safe_mark_status(
                        job_id, JobStatus.failed, finished_at=_now(),
                        # some exceptions (e.g. NotImplementedError) have an empty message
                        error=str(exc) or f"{exc.__class__.__name__} (no message; see server log)",
                        execution_meta={"auto_retry": {"attempts": attempt, "history": retry_history,
                                                        "gave_up_reason": "non_retryable" if non_retryable
                                                        else "max_attempts_reached"}},
                    )
                    return
                wait = settings.job_auto_retry_backoff_seconds * (2 ** (attempt - 1))
                _log.warning("event=job_auto_retry job_id=%s attempt=%d/%d wait=%.0fs error=%s",
                             job_id, attempt, max_attempts, wait, exc)
                await self._safe_mark_status(job_id, JobStatus.running,
                                             execution_meta={"auto_retry": {"attempts": attempt,
                                                                            "history": retry_history}})
                await asyncio.sleep(wait)

    async def _run_job_once(self, job_id: str) -> None:
        """One attempt. Raises on failure -- the caller (run_job) owns
        deciding whether to retry and marking the job's terminal status."""
        job = await self.jobs.get(job_id)
        if job is None:
            raise ScrapingError(f"job '{job_id}' disappeared mid-run")
        if await is_cancel_requested(job_id):
            # Another safe boundary -- nothing for this attempt (incremental
            # store, platform lock, browser) has opened yet, so there's
            # nothing to tear down.
            raise _JobCancelled(job_id)
        request = ScrapeJobRequest.model_validate(job["request"])
        adapter = get_adapter(request.platform.value)
        options = adapter.validate_options(request.options_for_platform())
        storage_opts = request.storage
        use_mongo = (storage_opts.mongodb if storage_opts and storage_opts.mongodb is not None
                     else settings.use_mongodb)

        store = await self._incremental_store(adapter, request, job_id, use_mongo)
        try:
            # Serialized per platform: two jobs for the same platform must
            # never run a browser against that platform's one persistent
            # Chrome profile at the same time. Scoped to just the scrape
            # call -- DB writes/export below don't touch the browser profile
            # and shouldn't wait on it.
            async with platform_locks.platform_lock(request.platform.value):
                if store is not None:
                    result = await adapter.scrape(request, options, run_id=job_id, hooks=store)
                else:
                    result = await adapter.scrape(request, options, run_id=job_id)
        finally:
            storage = await store.close() if store is not None else None
        result.raw_products = result_aggregator.dedupe_products(result.raw_products)

        if store is not None:
            records, todo = store.records_for(result.raw_products)
            if todo:  # e.g. products whose incremental mapping did not happen
                records += await asyncio.to_thread(
                    adapter.to_records, ScrapeResult(raw_products=todo, warnings=result.warnings,
                                                     run_meta=result.run_meta), request, job_id)
        else:
            records = await asyncio.to_thread(adapter.to_records, result, request, job_id)
        await self._assign_identity(records, request, use_mongo)
        normalizer.finalize(records)
        # Dump .to_mongo() exactly once per record here, instead of letting
        # upsert_many/split_records/export_records each re-dump the same
        # record separately.
        record_dicts = await asyncio.to_thread(lambda: [r.to_mongo() for r in records])
        # Products the incremental store already wrote are not written twice.
        pending_idx = [i for i, r in enumerate(records)
                      if store is None or r.source.source_item_id not in store.flushed]
        pending_dicts = [record_dicts[i] for i in pending_idx]
        if use_mongo:
            try:
                written = await self.records.upsert_many(pending_dicts, enabled=True) if pending_dicts else 0
                collections = await self._save_collections(job_id, pending_dicts) if pending_dicts else {}
                if pending_dicts:
                    # Lexicon sentiment/aspects/complaints -- the same, non-LLM
                    # classifier the reporting pipeline uses -- computed now so
                    # report_review_sentiments has this job's data immediately,
                    # instead of only after someone later requests a report.
                    await _sync_review_sentiments(pending_dicts)
            except Exception as exc:
                if not (storage_opts and storage_opts.mongodb):
                    raise  # service-wide MongoDB mode: same behaviour as before
                # Requested for this job only: keep the local files, report the failure.
                _log.error("event=mongodb_write_failed job_id=%s error=%s", job_id, exc)
                written, collections = 0, {"mongodb_error": str(exc)[:300]}
                result.warnings.append(f"MongoDB write failed, local files kept: {str(exc)[:200]}")
        else:  # local-only mode: the export below is the storage
            written, collections = 0, {"mongodb": "disabled"}
        if store is not None:
            written += len(store.flushed)
            collections = {"incremental": storage, "final": collections}
            self._merge_storage_stats(result.run_meta, store, storage)
        summary = quality_checker.summarize(records)

        # export_records does synchronous file I/O (JSON dump, full openpyxl
        # workbook build), which can block the event loop for a review-heavy
        # job -- offloaded to a thread so it doesn't stall other jobs/requests.
        exports = await asyncio.to_thread(
            self.local.export_records,
            request.platform.value, job_id, record_dicts, label=request.search.product,
            json_file=storage_opts.json_file if storage_opts else None,
            csv_file=storage_opts.csv if storage_opts else None,
            output_options=(
                request.output_options.model_dump()
                if request.platform.value == "twitter" and request.output_options
                else None
            ),
        )
        if not use_mongo:
            written = len(records) if exports else 0
            if not exports:
                raise ScrapingError("MongoDB is off for this job and no local file was written "
                                    "(enable storage.json / storage.csv or export_excel)")
        # The crash-safe .partial.jsonl is only a backup for a run that dies
        # mid-way; once the final export is written it is redundant. (This
        # used to check exports["reviews"], a key export_records no longer
        # produces, so the partial file was never removed.)
        if store is not None and exports:
            store.discard_partial_file()

        await self.jobs.mark_status(
            job_id, JobStatus.completed, finished_at=_now(),
            products_scraped=len(result.raw_products),
            records_written=written, quality=summary, exports=exports,
            execution_meta={**(result.run_meta or {}),
                            "warnings": result.warnings or None,
                            "storage": {"mongodb": use_mongo, "files": sorted(exports)}},
            collections=collections,
        )
        _log.info("event=job_completed job_id=%s products=%d records=%d",
                  job_id, len(result.raw_products), written)

    async def _incremental_store(self, adapter, request: ScrapeJobRequest, job_id: str,
                                 use_mongo: bool | None = None):
        """Incremental storage + resume for platforms that support it. A store
        that cannot start (e.g. MongoDB unreachable) falls back to the
        end-of-run write instead of failing the job."""
        if use_mongo is None:
            use_mongo = settings.use_mongodb
        if not use_mongo or not getattr(adapter, "supports_incremental", False):
            return None  # incremental store writes to MongoDB
        store = IncrementalStore(
            adapter, request, job_id, db=get_db(), records_repo=self.records,
            collections_repo=self.collections, assign_identity=self._assign_identity,
            export_dir=self.local.platform_dir(request.platform.value),
            batch_size=settings.storage_batch_size, resume_hours=settings.resume_completed_within_hours,
            queue_maxsize=settings.storage_queue_maxsize,
        )
        try:
            await store.start()
        except Exception as exc:
            _log.warning("event=incremental_store_unavailable job_id=%s error=%s", job_id, exc)
            return None
        return store

    @staticmethod
    def _merge_storage_stats(run_meta: dict, store: IncrementalStore, storage: dict) -> None:
        perf = (run_meta or {}).get("performance")
        if not perf:
            return
        for p in perf.get("per_product") or []:
            if p.get("product_id") in store.unique_stored:
                p["unique_reviews_stored"] = store.unique_stored[p["product_id"]]
        perf["unique_reviews_stored"] = storage.get("unique_reviews_stored")
        perf["storage_batches"] = storage.get("batches_written")
        perf["storage_errors"] = storage.get("write_errors")

    async def _save_collections(self, job_id: str, records: list[dict]) -> dict:
        """Also store the records split into products / retailers / reviews.
        Additive and isolated: a failure here is logged on the job and never
        fails the job or changes the records collection and exports."""
        try:
            return await self.collections.save_scraped_data(records)
        except Exception as exc:
            _log.exception("event=collections_save_failed job_id=%s", job_id)
            return {"error": str(exc)[:300]}

    @staticmethod
    def _should_enrich_youtube(request: ScrapeJobRequest, records: list[SocialMentionRecord]) -> bool:
        if request.platform == Platform.youtube or not records:
            return False
        if request.scraping_options.include_youtube is not None:
            return request.scraping_options.include_youtube
        return settings.youtube_enrichment_enabled

    @staticmethod
    def _linked_products(records: list[SocialMentionRecord]) -> list[dict]:
        by_pid: dict[str, dict] = {}
        ordered = sorted(records, key=lambda r: r.record_type != RECORD_TYPE_LISTING)
        for rec in ordered:
            products = rec.entities.products or []
            if not products:
                continue
            pe = products[0]
            pid = pe.product_id or rec.source.source_item_id
            if not pid or pid in by_pid:
                continue
            brands = rec.entities.brands or []
            by_pid[pid] = {
                "platform": rec.source.platform,
                "product_id": pid,
                "product_name": pe.product_name or rec.content.title,
                "brand": brands[0].brand_name if brands else None,
                "sku": pe.sku,
                "model_number": pe.model_number,
                "product_url": pe.product_url or rec.source.source_url,
                "canonical_product_id": pe.canonical_product_id,
                "variant_key": pe.variant_key,
            }
        return list(by_pid.values())

    async def _enrich_youtube(
        self,
        request: ScrapeJobRequest,
        job_id: str,
        records: list[SocialMentionRecord],
        result: ScrapeResult,
    ) -> list[SocialMentionRecord]:
        """Fetch YouTube videos, likes, and comments for each scraped product.
        Isolated so YouTube API errors never fail the primary platform scrape."""
        linked = self._linked_products(records)
        if not linked:
            return []
        try:
            yt_adapter = get_adapter(Platform.youtube.value)
            yt_records, yt_meta, yt_warnings = await yt_adapter.scrape_for_products(
                linked, request, job_id
            )
            result.warnings.extend(yt_warnings)
            result.run_meta["youtube"] = yt_meta
            _log.info(
                "event=youtube_enrichment_done job_id=%s products=%d videos=%s comments=%s records=%d",
                job_id,
                len(linked),
                yt_meta.get("videos_fetched", 0),
                yt_meta.get("comments_fetched", 0),
                len(yt_records),
            )
            return yt_records
        except Exception as exc:
            _log.exception("event=youtube_enrichment_failed job_id=%s", job_id)
            result.run_meta["youtube"] = {"status": "failed", "error": str(exc)[:300]}
            return []

    async def _assign_identity(
        self, records: list[SocialMentionRecord], request: ScrapeJobRequest,
        use_mongo: bool | None = None,
    ) -> None:
        if not records:
            return

        context = await self.provisioning.get_or_create_context()
        tenant_id = (context or {}).get("tenant_id")
        project_id = (context or {}).get("project_id")
        if not tenant_id or not project_id:
            raise ScrapingError("could not resolve tenant/project context")

        scope_ids = report_scope_ids(request.scraping_options.date_range)

        # Group by each record's own platform: a job can mix platforms (e.g. an
        # e-commerce scrape enriched with YouTube videos).
        by_platform: dict[str, list[SocialMentionRecord]] = {}
        for record in records:
            by_platform.setdefault(record.source.platform, []).append(record)

        reused = 0
        for plat, plat_records in by_platform.items():
            source_ids = [r.source.source_item_id for r in plat_records]
            assigned = await self.records.existing_ids_by_source(tenant_id, plat, source_ids,
                                                                 enabled=use_mongo)
            for record in plat_records:
                sid = record.source.source_item_id
                existing = assigned.get(sid)
                if existing is None:
                    assigned[sid] = record.id
                else:
                    record.id = existing
                    reused += 1
                record.tenant.tenant_id = tenant_id
                record.tenant.project_id = project_id
                record.tenant.report_scope_ids = scope_ids

        _log.info(
            "event=identity_assigned platforms=%s tenant_id=%s project_id=%s "
            "scope=%s records=%d reused_ids=%d",
            sorted(by_platform), tenant_id, project_id, scope_ids, len(records), reused,
        )
