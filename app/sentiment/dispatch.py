"""Hand-off from a finished scrape job to the sentiment job.

``enqueue`` never raises and never waits for LLM work: a failure here is
logged and the sweeper (``sentiment.sweep``) picks the job up later.
"""

from __future__ import annotations

import asyncio
import concurrent.futures

from app.core.config import settings
from app.core.logging import get_logger

_log = get_logger("sentiment.dispatch")

# Inline mode (no Celery): sentiment runs on its own single thread, never on
# the bounded pool the scrape jobs use, and one job at a time.
_inline_executor: concurrent.futures.ThreadPoolExecutor | None = None


def _get_inline_executor() -> concurrent.futures.ThreadPoolExecutor:
    global _inline_executor
    if _inline_executor is None:
        _inline_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="sentiment")
    return _inline_executor


def enqueue(job_id: str, *, force: bool = False, countdown: int = 5) -> bool:
    """Queue LLM sentiment for one scrape job. No-op unless enabled."""
    if not settings.sentiment_llm_enabled or not settings.use_mongodb:
        return False
    try:
        if settings.job_executor == "inline":
            _get_inline_executor().submit(_run_inline, job_id, force)
        else:
            from app.sentiment.tasks import process_sentiment_job  # noqa: PLC0415

            process_sentiment_job.apply_async(args=[job_id], kwargs={"force": force},
                                              queue="sentiment", countdown=countdown)
        _log.info("event=sentiment_job_enqueued job_id=%s executor=%s", job_id, settings.job_executor)
        return True
    except Exception as exc:
        _log.warning("event=sentiment_enqueue_failed job_id=%s error=%s -- the sweeper will retry",
                     job_id, exc)
        return False


def _run_inline(job_id: str, force: bool) -> None:
    from app.sentiment.service import SentimentService  # noqa: PLC0415

    async def run() -> None:
        service = SentimentService()
        result = await service.process_job(job_id, force=force)
        while result.get("continue"):
            result = await service.process_job(job_id, continuation=True)

    try:
        asyncio.run(run())
    except Exception:
        _log.exception("event=sentiment_inline_job_crashed job_id=%s", job_id)
