from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from datetime import datetime, timedelta, timezone

from app.captcha.anomaly_monitor import anomaly_monitor
from app.captcha.failure_category import classify_anomaly, classify_challenge, classify_exception
from app.captcha.models import (
    ChallengeState, CaptchaUnresolvedError, NON_TERMINAL_STATES, UNRESOLVED_TERMINAL_STATES,
)
from app.captcha.state_repository import state_repository as captcha_state_repository
from app.core.config import settings
from app.core.exceptions import JobCancelledError, ScrapingError
from app.core.logging import get_logger
from app.core.periods import report_scope_ids
from app.orchestrator import platform_locks, result_aggregator
from app.orchestrator.cancellation import clear_cancel_request, is_cancel_requested
from app.platforms.base import ScrapeResult
from app.platforms.categories import RECORD_TYPE_LISTING
from app.platforms.net_routing import NetworkRouteError
from app.platforms.registry import get_adapter
from app.processing import normalizer, quality_checker
from app.reporting.services.review_sentiment_sync import sync_records as _sync_review_sentiments
from app.sentiment import dispatch as sentiment_dispatch
from app.schemas.record import SocialMentionRecord
from app.schemas.scraping import JobStatus, Platform, ScrapeJobRequest, TERMINAL_JOB_STATUSES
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
    # Same deliberate stop, older wording still raised by Alibaba's engine.
    "browser was closed",
    # Instagram account checkpoint (risky email, suspended...): a retry lands
    # on the same page again (instagram.engine.CHECKPOINT_MARKER).
    "account checkpoint",
)


def _unwrap_captcha_unresolved(exc: Exception) -> CaptchaUnresolvedError | None:
    """Recovers a CaptchaUnresolvedError even if a platform engine wrapped it
    in its own exception type (e.g. instagram.engine.LoginRequired wraps it
    via `raise LoginRequired(...) from exc`, for a more specific message) --
    an isinstance check on the outer exception alone would miss it, silently
    turning an unresolved-CAPTCHA/notify-only failure back into an ordinary
    retryable error."""
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, CaptchaUnresolvedError):
            return seen
        seen = seen.__cause__
    return None


async def _job_has_open_challenge(job_id: str) -> bool:
    """Whether this job currently has a non-terminal captcha challenge (e.g.
    WAITING_FOR_HUMAN from Instagram's notify_only path) -- the one signal
    that survives even when a platform engine swallows the original
    exception into a plain string before it ever reaches here. Instagram's
    own engine.run() does exactly that: it catches LoginRequired internally,
    stores it as text on `self.aborted`, and returns normally; its adapter
    then raises a brand-new ScrapingError built from that string, with no
    `__cause__` and no surviving exception identity to unwrap. Querying the
    challenge this job's own attempt just created is the only way to still
    recognize "a human/out-of-band flow owns resuming this" in that case."""
    try:
        challenges = await captcha_state_repository.for_job(job_id)
    except Exception:
        return False
    return any(ChallengeState(c.state) in NON_TERMINAL_STATES for c in challenges)


async def _is_non_retryable(job_id: str, exc: Exception) -> bool:
    # Any unresolved CAPTCHA/access-restriction (headless with no one to hand
    # off to, a human wait that timed out, or an operator/user giving up) --
    # isinstance check is robust regardless of the specific reason string,
    # unlike substring-matching the message (app.captcha.job_coordinator
    # raises this with many different reason texts).
    if _unwrap_captcha_unresolved(exc) is not None:
        return True
    text = str(exc).lower()
    if any(marker in text for marker in _NON_RETRYABLE_MARKERS):
        return True
    return await _job_has_open_challenge(job_id)


async def _failure_category_for(job_id: str, exc: Exception, final_status: JobStatus) -> str | None:
    """Best-effort, operator-facing sub-classification of a terminal failure
    (see app.captcha.failure_category's 9-value taxonomy) for execution_meta
    -- purely a label, never used to decide retry behavior (that stays
    _is_non_retryable/_status_for_exception, unchanged)."""
    if final_status is JobStatus.access_restricted:
        try:
            challenges = await captcha_state_repository.for_job(job_id)
        except Exception:
            challenges = []
        unresolved = [c for c in challenges if ChallengeState(c.state) in UNRESOLVED_TERMINAL_STATES]
        return classify_challenge(unresolved[-1]).value if unresolved else None
    if final_status is JobStatus.network_error:
        return classify_exception(exc).value
    return None


async def _status_for_exception(job_id: str, exc: Exception) -> JobStatus:
    """Classify a terminal (non-retryable or retries-exhausted) job failure
    into a distinct outcome instead of a blanket `failed` -- so an access
    restriction and a genuine network failure are never conflated with each
    other or with an ordinary bug."""
    if _unwrap_captcha_unresolved(exc) is not None or await _job_has_open_challenge(job_id):
        return JobStatus.access_restricted
    if isinstance(exc, NetworkRouteError) or "net::err_" in str(exc).lower():
        return JobStatus.network_error
    return JobStatus.failed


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

    async def _safe_mark_status(
        self, job_id: str, status: JobStatus, *, expected_version: int | None = None, **extra
    ) -> None:
        """mark_status that never raises. A status *write* can fail for the
        same transient reason (e.g. a DB outage) that triggered this call in
        the first place; letting that escape would crash the retry loop
        itself and silently orphan the job at whatever status it last
        reached -- exactly the bug this guards against.

        A terminal write (completed/failed/completed_with_warnings/
        access_restricted/network_error) is nobody else's responsibility to
        retry -- once run_job's own loop gives up, this is the last chance to
        record the outcome -- so it gets its own short retry-with-backoff
        before being logged and dropped.

        ``expected_version``, when given, guards the write with
        JobRepository.mark_status_if_current_version: if the recovery task
        has since bumped execution_version (it decided this attempt was
        abandoned and redispatched a newer one), this attempt's own late
        terminal write becomes a no-op instead of clobbering the newer
        attempt's result."""
        attempts = 5 if status in TERMINAL_JOB_STATUSES else 1
        wait = 5.0
        for attempt in range(1, attempts + 1):
            try:
                if expected_version is None:
                    await self.jobs.mark_status(job_id, status, **extra)
                else:
                    applied = await self.jobs.mark_status_if_current_version(
                        job_id, expected_version, status, **extra)
                    if not applied:
                        _log.warning(
                            "event=mark_status_stale_version job_id=%s status=%s "
                            "expected_version=%d -- a newer attempt already owns this job",
                            job_id, status.value, expected_version)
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

    @staticmethod
    async def _safe_anomaly_eval(fn, **kwargs):
        """Anomaly monitoring is observability, never a precondition for the
        job itself -- a Mongo hiccup or bug in AnomalyMonitor must not fail
        or mask the real scrape outcome. Returns the monitor's own verdict
        (e.g. an AnomalyEvent or None) so a caller can fold it into the job's
        own reporting; every existing caller already discards the return
        value, so returning it now is purely additive."""
        try:
            return await fn(**kwargs)
        except Exception:
            _log.exception("event=anomaly_eval_failed fn=%s", getattr(fn, "__name__", fn))
            return None

    async def run_job(self, job_id: str) -> None:
        try:
            job = await self.jobs.get(job_id)
        except Exception as exc:
            # A transient read failure here (e.g. a DB outage) must not skip
            # the job outright -- fall through into the retry loop below,
            # which will re-fetch and handle it the same way any other
            # transient failure is handled.
            _log.warning("event=job_lookup_failed job_id=%s error=%s", job_id, exc)
            job = None
        if job is None:
            # Either a transient read failure, or this worker process is
            # reading a different/stale MongoDB than the one the job was
            # created in (see app/core/config.py's .env-precedence note --
            # this is exactly the "job_missing" incident that used to leave
            # a job stuck at `queued` forever with no visible error). Don't
            # silently no-op: fall through into the normal attempt loop so
            # _run_job_once's own re-fetch raises a proper ScrapingError that
            # gets logged, retried, and eventually marked terminal the same
            # way any other failure is -- instead of returning here with
            # nothing but a one-line warning. If this process genuinely can't
            # see the job's database, every write below is a no-op there too
            # (nothing to update) -- that's an inherent limit of fixing a
            # config-drift bug from inside the misconfigured process itself;
            # the actual recovery for that case is app.orchestrator.recovery's
            # beat task, running on whichever worker is correctly configured.
            _log.warning("event=job_missing job_id=%s", job_id)
            execution_version = None
        else:
            execution_version = job.get("execution_version", 1)

        # Claim this job_id for one execution attempt before doing any work.
        # Without this, a duplicate dispatch for the same job_id -- a Celery
        # task redelivered after its worker died mid-run (task_acks_late +
        # task_reject_on_worker_lost in app.workers.celery_app, with no
        # idempotency check at the task level), or a recovery.py redispatch
        # racing a still-alive original attempt -- runs adapter.scrape() and
        # export_records() a second time independently, duplicating every
        # local export file (export_records always stamps a fresh timestamp,
        # never dedupes) and hitting the target site twice. The claim is
        # stealable once its own liveness signal (last_heartbeat_at, falling
        # back to started_at) is as stale as app.orchestrator.recovery would
        # already consider "abandoned" -- so a genuinely stuck job's claim
        # still gets picked up by a fresh/recovered attempt.
        run_token = uuid.uuid4().hex
        stale_cutoff = _now() - timedelta(minutes=settings.job_heartbeat_timeout_minutes)
        claimed = await self.jobs.try_claim_run(job_id, run_token, stale_cutoff)
        if not claimed:
            _log.warning(
                "event=job_already_running_elsewhere job_id=%s -- a liveness-current claim on "
                "this job_id already exists, skipping this duplicate execution attempt instead "
                "of re-running the whole scrape+export pipeline", job_id)
            return
        try:
            await self._run_job_attempts(job_id, execution_version)
        finally:
            await self.jobs.release_run(job_id, run_token)

    async def _run_job_attempts(self, job_id: str, execution_version: int | None) -> None:
        await self._safe_mark_status(job_id, JobStatus.running, started_at=_now())
        ticker = asyncio.create_task(self._heartbeat_ticker(job_id))
        try:
            await self._run_job_attempts_body(job_id, execution_version)
        finally:
            ticker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await ticker

    async def _heartbeat_ticker(self, job_id: str) -> None:
        """Keeps this job's liveness signal fresh for the whole duration of an
        attempt, independent of any platform's own record-flow heartbeat.
        ``IncrementalStore`` only ticks once records start flowing, and it
        only runs at all for incremental-capable platforms (Alibaba/Amazon/
        BestBuy/Samsung/Walmart) -- Flipkart/Instagram/YouTube/Twitter/
        GoogleNews never opt in, so they never wrote a heartbeat at all
        before this. Without this ticker, any run that legitimately takes
        longer than settings.job_heartbeat_timeout_minutes before its first
        record (slow page load, proxy negotiation, a large catalog) -- or any
        run at all on one of those five platforms -- looked identical to a
        truly abandoned job to app.orchestrator.recovery, which redispatched
        it, over and over, before it ever got a chance to finish. A genuinely
        hung attempt (the event loop itself blocked, not just slow) still
        stops this ticker too, since it is cooperatively scheduled on that
        same loop -- so a real deadlock is still caught."""
        interval = max(5.0, settings.job_heartbeat_min_interval_seconds)
        while True:
            await asyncio.sleep(interval)
            try:
                await self.jobs.heartbeat(job_id)
            except Exception:
                _log.warning("event=job_heartbeat_tick_failed job_id=%s", job_id)

    async def _run_job_attempts_body(self, job_id: str, execution_version: int | None) -> None:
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
                                             error="cancelled by request",
                                             expected_version=execution_version)
                return
            try:
                await self._run_job_once(job_id, expected_version=execution_version)
                return
            except (_JobCancelled, JobCancelledError):
                await clear_cancel_request(job_id)
                _log.info("event=job_cancelled job_id=%s attempt=%d/%d", job_id, attempt, max_attempts)
                await self._safe_mark_status(job_id, JobStatus.cancelled, finished_at=_now(),
                                             error="cancelled by request",
                                             expected_version=execution_version)
                return
            except Exception as exc:
                _log.exception("event=job_attempt_failed job_id=%s attempt=%d/%d", job_id, attempt, max_attempts)
                retry_history.append({"attempt": attempt, "error": str(exc)[:300]})
                non_retryable = await _is_non_retryable(job_id, exc)
                if non_retryable or attempt >= max_attempts:
                    final_status = await _status_for_exception(job_id, exc)
                    failure_category = await _failure_category_for(job_id, exc, final_status)
                    await self._safe_mark_status(
                        job_id, final_status, finished_at=_now(),
                        # some exceptions (e.g. NotImplementedError) have an empty message
                        error=str(exc) or f"{exc.__class__.__name__} (no message; see server log)",
                        execution_meta={"auto_retry": {"attempts": attempt, "history": retry_history,
                                                        "gave_up_reason": "non_retryable" if non_retryable
                                                        else "max_attempts_reached"},
                                        "failure_category": failure_category},
                        expected_version=execution_version,
                    )
                    return
                wait = settings.job_auto_retry_backoff_seconds * (2 ** (attempt - 1))
                _log.warning("event=job_auto_retry job_id=%s attempt=%d/%d wait=%.0fs error=%s",
                             job_id, attempt, max_attempts, wait, exc)
                await self._safe_mark_status(job_id, JobStatus.running,
                                             execution_meta={"auto_retry": {"attempts": attempt,
                                                                            "history": retry_history}})
                await asyncio.sleep(wait)

    async def _run_job_once(self, job_id: str, *, expected_version: int | None = None) -> None:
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
        started = time.monotonic()
        try:
            # Serialized per platform: two jobs for the same platform must
            # never run a browser against that platform's one persistent
            # Chrome profile at the same time. Scoped to just the scrape
            # call -- DB writes/export below don't touch the browser profile
            # and shouldn't wait on it.
            async with platform_locks.platform_lock(request.platform.value):
                try:
                    if store is not None:
                        result = await adapter.scrape(request, options, run_id=job_id, hooks=store)
                    else:
                        result = await adapter.scrape(request, options, run_id=job_id)
                except Exception as exc:
                    await self._safe_anomaly_eval(
                        anomaly_monitor.evaluate_job_exception,
                        platform=request.platform.value, job_id=job_id, exc=exc,
                    )
                    raise
        finally:
            storage = await store.close() if store is not None else None
        result.raw_products = result_aggregator.dedupe_products(result.raw_products)
        anomaly_event = await self._safe_anomaly_eval(
            anomaly_monitor.evaluate_scrape_result,
            platform=request.platform.value, job_id=job_id, products_found=len(result.raw_products),
        )
        await self._safe_anomaly_eval(
            anomaly_monitor.evaluate_response_time,
            platform=request.platform.value, job_id=job_id, elapsed_seconds=time.monotonic() - started,
        )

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
            except Exception as exc:
                if not (storage_opts and storage_opts.mongodb):
                    raise  # service-wide MongoDB mode: same behaviour as before
                # Requested for this job only: keep the local files, report the failure.
                _log.error("event=mongodb_write_failed job_id=%s error=%s", job_id, exc)
                written, collections = 0, {"mongodb_error": str(exc)[:300]}
                result.warnings.append(f"MongoDB write failed, local files kept: {str(exc)[:200]}")
            if pending_dicts:
                # Lexicon sentiment/aspects/complaints -- the same, non-LLM
                # classifier the reporting pipeline uses -- computed now so
                # report_review_sentiments has this job's data immediately,
                # instead of only after someone later requests a report.
                # Deliberately outside the records/collections try/except
                # above: sync_records already swallows its own exceptions,
                # but keeping it out of that block means a sentiment-sync-only
                # failure (if that safety net is ever changed) can never be
                # mislabeled as a MongoDB write failure and wrongly trigger
                # the local-only fallback path for this job.
                await _sync_review_sentiments(pending_dicts)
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

        # adapter.scrape() returned without raising -- but some platform
        # engines (Alibaba, Samsung) treat an unresolved CAPTCHA/access
        # restriction as a soft "stop early, keep partial results" signal
        # rather than letting it propagate, so a normal return here does NOT
        # by itself mean access was never restricted. Check the persisted
        # challenge state for this job (written by app.captcha regardless of
        # whether the platform engine swallows the exception) to tell a
        # clean completion apart from one that quietly hit an unresolved
        # block.
        try:
            challenges = await captcha_state_repository.for_job(job_id)
        except Exception:
            _log.exception("event=captcha_state_lookup_failed job_id=%s", job_id)
            challenges = []
        unresolved = [c for c in challenges if ChallengeState(c.state) in UNRESOLVED_TERMINAL_STATES]
        products_found = len(result.raw_products)
        failure_category: str | None = None
        if unresolved and products_found == 0:
            final_status = JobStatus.access_restricted
            failure_category = classify_challenge(unresolved[-1]).value
        elif unresolved or result.warnings:
            final_status = JobStatus.completed_with_warnings
            if unresolved:
                failure_category = classify_challenge(unresolved[-1]).value
            elif anomaly_event is not None:
                # No confirmed challenge, but the independent anomaly layer
                # flagged this result as suspiciously empty/degraded relative
                # to the platform's own recent history -- a *possible* soft
                # block, never conflated with a confirmed one.
                category = classify_anomaly(anomaly_event)
                failure_category = category.value if category else None
        else:
            final_status = JobStatus.completed
        if unresolved:
            _log.warning("event=job_finished_with_unresolved_challenge job_id=%s status=%s "
                         "challenge_ids=%s", job_id, final_status.value,
                         [c.challenge_id for c in unresolved])

        final_fields = dict(
            finished_at=_now(),
            products_scraped=len(result.raw_products),
            records_written=written, quality=summary, exports=exports,
            # Clears any `error` left over from an earlier failed attempt of
            # this same job_id (e.g. a prior "no browser to hand off to"
            # failure, retried via Instagram's "Log in now" and now actually
            # succeeding) -- otherwise that stale text sits in the job
            # document forever, showing up next to a genuine completion.
            error=None,
            execution_meta={**(result.run_meta or {}),
                            "warnings": result.warnings or None,
                            "storage": {"mongodb": use_mongo, "files": sorted(exports)},
                            "failure_category": failure_category,
                            "unresolved_challenge_ids": [c.challenge_id for c in unresolved] or None},
            collections=collections,
        )
        if expected_version is None:
            await self.jobs.mark_status(job_id, final_status, **final_fields)
        else:
            applied = await self.jobs.mark_status_if_current_version(
                job_id, expected_version, final_status, **final_fields)
            if not applied:
                _log.warning(
                    "event=job_completed_but_stale_version job_id=%s expected_version=%d -- "
                    "recovery already redispatched this job under a newer attempt; "
                    "this attempt's completed work was still written to the data "
                    "collections above, only the job status write was discarded",
                    job_id, expected_version)
        _log.info("event=job_completed job_id=%s status=%s products=%d records=%d",
                  job_id, final_status.value, len(result.raw_products), written)
        if use_mongo and final_status is not JobStatus.access_restricted:
            # LLM review sentiment runs as an independent background job
            # (app/sentiment) over the reviews this job saved. Fire-and-forget:
            # enqueue never raises, never waits, and is a no-op unless
            # settings.sentiment_llm_enabled.
            sentiment_dispatch.enqueue(job_id)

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
            batch_size=settings.storage_batch_size, resume_hours=settings.resume_completed_within_hours,
            queue_maxsize=settings.storage_queue_maxsize,
            job_repo=self.jobs, heartbeat_min_interval_seconds=settings.job_heartbeat_min_interval_seconds,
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
