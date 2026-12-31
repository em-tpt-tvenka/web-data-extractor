from __future__ import annotations

import asyncio
import concurrent.futures
import sys
from datetime import datetime, timezone

from pydantic import ValidationError

from app.core import identifiers
from app.core.config import settings
from app.core.exceptions import (
    JobNotFoundError,
    PlatformNotSupportedError,
    RequestValidationError,
    ScrapingError,
)
from app.core.logging import get_logger
from app.platforms import registry
from app.schemas.scraping import (
    TERMINAL_JOB_STATUSES,
    JobCreatedResponse,
    JobStatus,
    JobStatusResponse,
    ScrapeJobRequest,
)
from app.storage.repositories.job_repository import JobRepository

_log = get_logger("job_manager")

_INLINE_TASKS: set[asyncio.Task] = set()

# Windows inline dispatch only: a bounded pool instead of one unbounded
# daemon=True OS thread per job (a burst of job creations previously had no
# cap on simultaneously-running browser automations/memory). Lazily created
# so importing this module never touches threads.
_inline_windows_executor: concurrent.futures.ThreadPoolExecutor | None = None


def _get_inline_windows_executor() -> concurrent.futures.ThreadPoolExecutor:
    global _inline_windows_executor
    if _inline_windows_executor is None:
        _inline_windows_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, settings.inline_windows_max_concurrent_jobs),
            thread_name_prefix="inline-job",
        )
    return _inline_windows_executor

# Cooperative cancellation flags live in app.orchestrator.cancellation (shared
# with the worker process through Redis); re-exported here for old imports.
from app.orchestrator.cancellation import (  # noqa: E402,F401
    _CANCEL_REQUESTED,
    cancel_requested,
    clear_cancel_requested,
    request_cancel,
)

class JobManager:
    def __init__(self) -> None:
        self.jobs = JobRepository()

    async def create_job(self, request: ScrapeJobRequest) -> JobCreatedResponse:
        platform = request.platform.value
        if not registry.is_supported(platform):
            raise PlatformNotSupportedError(f"platform '{platform}' is not supported")

        adapter = registry.get_adapter(platform)
        try:
            adapter.validate_options(request.options_for_platform())
        except ValidationError as exc:
            raise RequestValidationError(
                f"invalid platform_options for {platform}: {exc.errors()}"
            )
        try:
            adapter.validate_request(request)
        except ValueError as exc:
            raise RequestValidationError(f"invalid request for {platform}: {exc}")

        job_id = identifiers.execution_id(platform)
        created_at = datetime.now(timezone.utc)
        await self.jobs.create(job_id, platform, request.model_dump(mode="json"))

        await self.jobs.mark_status(job_id, JobStatus.queued)
        try:
            self._dispatch(job_id)
        except Exception as exc:
            await self.jobs.mark_status(job_id, JobStatus.failed, error=f"enqueue failed: {exc}")
            raise ScrapingError(f"could not enqueue job: {exc}")

        _log.info(
            "event=job_created job_id=%s platform=%s executor=%s",
            job_id, platform, settings.job_executor,
        )
        return JobCreatedResponse(
            job_id=job_id, status=JobStatus.queued,
            platform=request.platform, created_at=created_at,
        )

    async def get_job(self, job_id: str) -> JobStatusResponse:
        doc = await self.jobs.get(job_id)
        if doc is None:
            raise JobNotFoundError(f"job '{job_id}' not found")
        return JobStatusResponse(
            job_id=doc["job_id"],
            status=doc["status"],
            platform=doc["platform"],
            created_at=doc["created_at"],
            started_at=doc.get("started_at"),
            finished_at=doc.get("finished_at"),
            products_scraped=doc.get("products_scraped", 0),
            records_written=doc.get("records_written", 0),
            exports=doc.get("exports"),
            execution_meta=doc.get("execution_meta"),
            error=doc.get("error"),
            recovery_count=doc.get("recovery_count", 0),
        )

    async def list_jobs(self, limit: int = 200) -> list[dict]:
        """Server-side job history for Jobs Monitor/Overview -- replaces the
        old client-only (localStorage) tracking, which only ever showed jobs
        started from one specific browser."""
        docs = await self.jobs.list_all(limit)
        return [self._to_list_item(d) for d in docs]

    @staticmethod
    def _to_list_item(doc: dict) -> dict:
        search = ((doc.get("request") or {}).get("search") or {})
        return {
            "job_id": doc["job_id"],
            "platform": doc["platform"],
            # The product/keyword searched for, e.g. "vivo X500 Pro Max" --
            # falls back to the platform name for an older/malformed request.
            "label": search.get("product") or doc["platform"],
            "status": doc["status"],
            "created_at": doc.get("created_at"),
            "started_at": doc.get("started_at"),
            "finished_at": doc.get("finished_at"),
            "products_scraped": doc.get("products_scraped", 0),
            "records_written": doc.get("records_written", 0),
            "error": doc.get("error"),
            "execution_meta": doc.get("execution_meta"),
            "recovery_count": doc.get("recovery_count", 0),
        }

    async def reconcile_orphaned_jobs(self) -> int:
        """Called once at startup. Only meaningful for job_executor=inline:
        there, a job's execution *is* an asyncio task inside this API server
        process, so a job still `pending`/`queued`/`running` when the server
        stops (restart, crash, -Force kill) has that task destroyed with
        nothing left to ever mark it finished -- it would otherwise show as
        `running` forever. Skipped entirely for job_executor=celery: there, a
        job runs in a separate, independently long-lived worker process, so
        the API server restarting says nothing about whether that job is
        still genuinely in progress. `waiting_for_verification` is also left
        alone even in inline mode: that state is resumed by a human resolving
        the CAPTCHA via a separate API call, not by the original task."""
        if settings.job_executor != "inline":
            return 0
        orphaned = await self.jobs.list_by_status({
            JobStatus.pending.value, JobStatus.queued.value, JobStatus.running.value,
        })
        now = datetime.now(timezone.utc)
        for doc in orphaned:
            await self.jobs.mark_status(
                doc["job_id"], JobStatus.failed, finished_at=now,
                error="interrupted: the server restarted while this job was running",
            )
            _log.warning("event=job_orphan_reconciled job_id=%s previous_status=%s",
                        doc["job_id"], doc.get("status"))
        if orphaned:
            _log.info("event=orphaned_jobs_reconciled count=%d", len(orphaned))
        return len(orphaned)

    async def cancel_job(self, job_id: str) -> JobStatusResponse:
        """Request cancellation; idempotent and never rewrites a job that's
        already finished. A job that hasn't started yet (pending/queued) is
        marked cancelled immediately -- nothing to interrupt. A running job
        is flagged for the orchestrator to observe cooperatively; its status
        only becomes `cancelled` once it actually stops at a safe boundary,
        so `get_job` may still briefly report `running` right after this
        call returns.

        Whatever the job's status, its open verification requests are closed:
        a headless worker's job finishes right after raising one, so the
        request outlives the job and nothing else would ever close it."""
        doc = await self.jobs.get(job_id)
        if doc is None:
            raise JobNotFoundError(f"job '{job_id}' not found")
        status = JobStatus(doc["status"])
        if status in TERMINAL_JOB_STATUSES:
            await self._cancel_open_challenges(job_id)
            return await self.get_job(job_id)
        if status in (JobStatus.pending, JobStatus.queued):
            await self.jobs.mark_status(
                job_id, JobStatus.cancelled, finished_at=datetime.now(timezone.utc),
                error="cancelled before it started running",
            )
            _log.info("event=job_cancelled_before_start job_id=%s", job_id)
        elif status is JobStatus.running and self._is_orphaned(doc):
            # No heartbeat within the timeout: no worker is driving this job
            # (worker killed, Redis/Mongo restarted under it), so nobody would
            # ever observe the cooperative flag -- finish it here instead.
            await request_cancel(job_id)  # in case a slow worker is still alive
            await self.jobs.mark_status(
                job_id, JobStatus.cancelled, finished_at=datetime.now(timezone.utc),
                error="cancelled: no worker was running this job (no heartbeat)",
            )
            _log.info("event=job_cancelled_orphaned job_id=%s", job_id)
        else:
            await request_cancel(job_id)
            _log.info("event=job_cancel_requested job_id=%s", job_id)
        await self._cancel_open_challenges(job_id)
        return await self.get_job(job_id)

    @staticmethod
    async def _cancel_open_challenges(job_id: str) -> None:
        from app.captcha.models import ChallengeState, utcnow  # noqa: PLC0415  (avoids import cycle)
        from app.captcha.state_repository import state_repository  # noqa: PLC0415

        for challenge in await state_repository.pending(job_id=job_id):
            await state_repository.set_state(
                challenge.challenge_id, ChallengeState.CANCELLED.value,
                resolved_at=utcnow(), notes="job cancelled",
            )
            _log.info("event=captcha_cancelled_with_job job_id=%s challenge_id=%s",
                      job_id, challenge.challenge_id)

    @staticmethod
    def _is_orphaned(doc: dict) -> bool:
        """Same staleness rule recovery.recover_stuck_jobs uses: last
        heartbeat (or started_at if none was ever written) older than
        settings.job_heartbeat_timeout_minutes."""
        from app.orchestrator.recovery import age_minutes  # noqa: PLC0415  (avoids import cycle)

        heartbeat_age = age_minutes(doc.get("last_heartbeat_at"))
        age = heartbeat_age if heartbeat_age is not None else age_minutes(doc.get("started_at"))
        return age is not None and age >= settings.job_heartbeat_timeout_minutes

    @staticmethod
    def _dispatch(job_id: str) -> None:
        if settings.job_executor == "inline":
            JobManager._dispatch_inline(job_id)
            return
        from app.workers.tasks import run_scrape_job

        run_scrape_job.delay(job_id)

    @staticmethod
    def _dispatch_inline(job_id: str) -> None:
        if sys.platform == "win32":
            # uvicorn --reload (and some hosts) run a SelectorEventLoop on Windows,
            # which cannot start subprocesses, so Playwright fails to launch Chrome
            # (NotImplementedError, empty message). Run the job on its own
            # Proactor loop in a worker thread; this also keeps the API responsive.
            # The thread comes from a bounded pool (not one unbounded daemon
            # thread per job) -- a burst of job creations queues past the pool's
            # size instead of spawning more OS threads -- and the resulting task
            # is tracked in the same _INLINE_TASKS set the non-Windows asyncio.Task
            # path uses below, so main.py's graceful shutdown drain covers both.
            task = asyncio.create_task(JobManager._run_inline_via_executor(job_id), name=job_id)
            _INLINE_TASKS.add(task)
            task.add_done_callback(_INLINE_TASKS.discard)
            return
        task = asyncio.create_task(JobManager._run_inline(job_id), name=job_id)
        _INLINE_TASKS.add(task)
        task.add_done_callback(_INLINE_TASKS.discard)

    @staticmethod
    async def _run_inline_via_executor(job_id: str) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            _get_inline_windows_executor(), JobManager._run_in_proactor_thread, job_id)

    @staticmethod
    def _run_in_proactor_thread(job_id: str) -> None:
        loop = asyncio.ProactorEventLoop()  # type: ignore[attr-defined]  # Windows only
        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(JobManager._run_inline(job_id))
        finally:
            loop.close()

    @staticmethod
    async def _run_inline(job_id: str) -> None:
        from app.orchestrator.engine import Orchestrator

        try:
            await Orchestrator().run_job(job_id)
        except Exception:
            _log.exception("event=inline_job_crashed job_id=%s", job_id)


# One shared instance instead of each router module constructing its own --
# JobManager is stateless beyond a JobRepository property that just delegates
# to the shared database connection.
job_manager = JobManager()
