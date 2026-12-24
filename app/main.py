import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.v1 import captcha, jobs, news_configs, ops, platforms, records, scraping, social
from app.captcha.anomaly_repository import anomaly_repository, baseline_repository
from app.captcha.event_repository import event_repository
from app.captcha.state_repository import state_repository as captcha_state_repository
from app.core.config import settings
from app.core.exceptions import AppError
from app.core.logging import configure_logging, get_logger
from app.orchestrator.job_manager import _INLINE_TASKS, job_manager
from app.reporting.api import guidance_routes as reporting_guidance_routes
from app.reporting.api import routes as reporting_routes
from app.reporting.catalog.migrations import run_reporting_migrations
from app.reporting.repositories.indexes import ensure_reporting_indexes
from app.storage.database import ensure_indexes
from app.storage.repositories.news_search_config_repository import NewsSearchConfigRepository

news_search_config_repository = NewsSearchConfigRepository()

_log = get_logger("app")

@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    try:
        await ensure_indexes()
        if settings.use_mongodb:
            await ensure_reporting_indexes()
            # Report module/section catalog (database-backed): applies the
            # one-time seed/backfill migration; a no-op once recorded.
            await run_reporting_migrations()
            await captcha_state_repository.ensure_indexes()
            await anomaly_repository.ensure_indexes()
            await baseline_repository.ensure_indexes()
            await event_repository.ensure_indexes()
            await news_search_config_repository.ensure_indexes()
        else:
            _log.info("event=mongodb_disabled msg=scraped data is saved to local JSON/Excel only")
    except Exception as exc:
        _log.warning("event=index_setup_failed error=%s", exc)
    try:
        reconciled = await job_manager.reconcile_orphaned_jobs()
        if reconciled:
            _log.warning("event=startup_orphaned_jobs_marked_failed count=%d", reconciled)
    except Exception as exc:
        _log.warning("event=orphan_reconciliation_failed error=%s", exc)
    yield
    # Graceful drain: a restart used to kill every in-flight inline job
    # outright (observed repeatedly in practice), discarding all progress on
    # whatever was running. Give active jobs a bounded window to reach their
    # own terminal mark_status call instead of being cut off mid-scrape.
    # Nothing here cancels a task -- a normal restart must not silently
    # cancel a job; one still running after the window elapses is simply
    # logged as abandoned and left to the process's own teardown, exactly as
    # before, but only for the jobs that didn't finish in time.
    if _INLINE_TASKS:
        pending = set(_INLINE_TASKS)
        _log.warning("event=shutdown_draining_jobs count=%d timeout=%.0fs",
                     len(pending), settings.shutdown_drain_seconds)
        done, still_pending = await asyncio.wait(
            pending, timeout=settings.shutdown_drain_seconds
        )
        _log.info("event=shutdown_drain_done completed=%d abandoned=%d",
                  len(done), len(still_pending))
        for task in still_pending:
            _log.warning("event=shutdown_job_abandoned job_id=%s", task.get_name())

app = FastAPI(title=settings.app_name, lifespan=lifespan)

@app.exception_handler(AppError)
async def _app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.code, "message": exc.message}},
    )

@app.get("/health", tags=["health"])
async def health() -> dict[str, str]:
    return {"status": "ok"}

for module in (scraping, social, jobs, platforms, captcha, records, reporting_routes,
               reporting_guidance_routes, ops, news_configs):
    app.include_router(module.router, prefix=settings.api_v1_prefix)
