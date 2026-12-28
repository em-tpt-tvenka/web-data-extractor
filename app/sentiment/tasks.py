"""Celery tasks for LLM sentiment. All routed to the ``sentiment`` queue
(celery_app.task_routes), consumed only by the ``sentiment-worker`` service,
so they never take a scraping worker slot."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from app.core.config import settings
from app.core.logging import get_logger
from app.sentiment.repository import SentimentRepository, now
from app.sentiment.service import SentimentService
from app.workers.celery_app import celery_app

_log = get_logger("sentiment.tasks")

_SWEEP_LIMIT = 50
_STALE_PROCESSING_MINUTES = 30
_FINISHED_SCRAPE_STATUSES = ["completed", "completed_with_warnings", "failed", "cancelled", "network_error"]


@celery_app.task(name="sentiment.process_job", bind=True, max_retries=3, default_retry_delay=60,
                 soft_time_limit=settings.sentiment_task_budget_seconds + 420,
                 time_limit=settings.sentiment_task_budget_seconds + 520)
def process_sentiment_job(self, job_id: str, continuation: bool = False, force: bool = False) -> dict:
    _log.info("event=sentiment_task_start job_id=%s continuation=%s task_id=%s",
              job_id, continuation, self.request.id)
    try:
        result = asyncio.run(SentimentService().process_job(job_id, continuation=continuation, force=force))
    except Exception as exc:
        # Unexpected error (e.g. MongoDB down): retry the task; the cursor
        # makes this resume rather than restart.
        _log.exception("event=sentiment_task_error job_id=%s", job_id)
        raise self.retry(exc=exc, kwargs={"job_id": job_id, "continuation": True, "force": force})
    if result.get("continue"):
        process_sentiment_job.apply_async(args=[job_id], kwargs={"continuation": True}, queue="sentiment")
    return result


@celery_app.task(name="sentiment.reprocess")
def reprocess_sentiment_job(job_id: str, force: bool = True) -> bool:
    """Re-run one scrape job's sentiment. force=True re-classifies even
    unchanged reviews (e.g. after switching model or prompt)."""
    process_sentiment_job.apply_async(args=[job_id], kwargs={"force": force}, queue="sentiment")
    return True


async def sweep_pending() -> dict:
    """Safety net, every few minutes: queue (1) recently finished scrape jobs
    that never got a sentiment job (hand-off missed, or the scrape failed
    after saving some reviews), (2) failed / partial sentiment jobs whose
    retry time has come, (3) runs stuck at processing (worker lost)."""
    if not settings.sentiment_llm_enabled or not settings.use_mongodb:
        return {"enabled": False}
    repo = SentimentRepository()
    since = now() - timedelta(hours=settings.sentiment_sweep_lookback_hours)
    finished = [d["job_id"] for d in await repo.recent_finished_scrape_jobs(
        since, _FINISHED_SCRAPE_STATUSES, limit=500)]
    known = await repo.existing_job_ids(finished)
    missing = [j for j in finished if j not in known][:_SWEEP_LIMIT]
    retry = await repo.jobs_due_for_retry(settings.sentiment_max_attempts, _SWEEP_LIMIT)
    stale = await repo.stale_processing_jobs(now() - timedelta(minutes=_STALE_PROCESSING_MINUTES), _SWEEP_LIMIT)
    for job_id in missing + retry:
        process_sentiment_job.apply_async(args=[job_id], queue="sentiment")
    for job_id in stale:
        process_sentiment_job.apply_async(args=[job_id], kwargs={"continuation": True}, queue="sentiment")
    summary = {"missing": missing, "retry": retry, "stale": stale}
    if missing or retry or stale:
        _log.info("event=sentiment_sweep queued missing=%d retry=%d stale=%d",
                  len(missing), len(retry), len(stale))
    return summary


@celery_app.task(name="sentiment.sweep")
def sweep_sentiment_jobs() -> dict:
    return asyncio.run(sweep_pending())
