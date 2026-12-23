"""Celery beat task support for Google News / News Intelligence scheduling.

Two mechanisms coexist:
- ``refresh_tracked_news`` (legacy): one job per entry in
  ``settings.google_news_tracked_brands``, kept only for backward
  compatibility with any existing deployment that already set that env var.
- ``run_scheduled_news_configs`` (current, user-driven): polls the
  ``news_search_configurations`` collection (see
  ``app.storage.repositories.news_search_config_repository``) for due
  configs created via ``POST /api/v1/news/configs`` and dispatches each one
  through the same ``JobManager.create_job()`` the manual
  ``POST /api/v1/scraping/jobs`` endpoint uses -- not a second scheduling
  system, just a second source of due work for the one job pipeline."""

from __future__ import annotations

from app.core.config import settings
from app.core.logging import get_logger
from app.orchestrator.job_manager import job_manager
from app.schemas.scraping import TERMINAL_JOB_STATUSES, JobStatus, Platform, ScrapeJobRequest
from app.storage.repositories.news_search_config_repository import NewsSearchConfigRepository

_log = get_logger("google_news.scheduler")
_configs = NewsSearchConfigRepository()


def _parse_tracked(value: str) -> list[tuple[str, str | None]]:
    """``"Acme,Acme:warranty,Globex"`` ->
    ``[("Acme", None), ("Acme", "warranty"), ("Globex", None)]``."""
    out: list[tuple[str, str | None]] = []
    for raw in (value or "").split(","):
        item = raw.strip()
        if not item:
            continue
        if ":" in item:
            brand, keyword = item.split(":", 1)
            brand, keyword = brand.strip(), keyword.strip() or None
        else:
            brand, keyword = item, None
        if brand:
            out.append((brand, keyword))
    return out


async def refresh_tracked_news() -> dict:
    tracked = _parse_tracked(settings.google_news_tracked_brands)
    if not tracked:
        return {"jobs_created": 0, "tracked": 0, "job_ids": [], "errors": []}

    created: list[str] = []
    errors: list[str] = []
    for brand, keyword in tracked:
        request = ScrapeJobRequest(
            platform=Platform.google_news,
            search={
                "product": keyword or brand,
                "brand": brand,
                "keywords": [keyword] if keyword else [],
                "marketplace": "news.google.com",
                "language": settings.google_news_language,
            },
        )
        try:
            resp = await job_manager.create_job(request)
            created.append(resp.job_id)
        except Exception as exc:
            _log.warning(
                "event=news_refresh_job_failed brand=%s keyword=%s error=%s",
                brand, keyword, exc,
            )
            errors.append(f"{brand}:{keyword or ''}: {exc}")

    _log.info("event=news_refresh_dispatched jobs=%d tracked=%d", len(created), len(tracked))
    return {"jobs_created": len(created), "tracked": len(tracked), "job_ids": created, "errors": errors}


async def _is_still_running(job_id: str | None) -> bool:
    if not job_id:
        return False
    try:
        job = await job_manager.get_job(job_id)
    except Exception:
        return False  # unknown job: treat as not running rather than stall the config forever
    return job.status not in TERMINAL_JOB_STATUSES


async def run_scheduled_news_configs() -> dict:
    """Poll ``news_search_configurations`` for configs due to run, skip any
    whose previous job is still in flight (checked against the live job
    status, never a cached field), dispatch the rest, and advance each
    dispatched config's schedule. Never raises for one config's failure --
    every other due config still gets its turn."""
    due = await _configs.due_configs()
    dispatched: list[str] = []
    skipped_running: list[str] = []
    errors: list[str] = []

    for cfg in due:
        config_id = cfg["_id"]
        if await _is_still_running(cfg.get("last_job_id")):
            skipped_running.append(config_id)
            continue

        search = dict(cfg.get("search") or {})
        options = dict(cfg.get("options") or {})
        try:
            request = ScrapeJobRequest(
                platform=Platform.google_news,
                search=search,
                platform_options={"google_news": options} if options else {},
            )
            resp = await job_manager.create_job(request)
        except Exception as exc:
            _log.warning("event=news_scheduled_config_failed config_id=%s error=%s", config_id, exc)
            errors.append(f"{config_id}: {exc}")
            await _configs.advance_schedule(config_id, frequency=cfg.get("frequency", "daily"))
            continue

        await _configs.mark_dispatched(config_id, job_id=resp.job_id)
        await _configs.advance_schedule(config_id, frequency=cfg.get("frequency", "daily"))
        dispatched.append(resp.job_id)

    _log.info(
        "event=news_scheduled_configs_run due=%d dispatched=%d skipped_running=%d errors=%d",
        len(due), len(dispatched), len(skipped_running), len(errors),
    )
    return {
        "due": len(due), "dispatched": len(dispatched), "job_ids": dispatched,
        "skipped_running": skipped_running, "errors": errors,
    }
