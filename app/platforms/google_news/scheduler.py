"""Daily Celery beat task support: build one Google News scrape job per
tracked brand/keyword in ``settings.google_news_tracked_brands``, dispatched
through the same ``JobManager.create_job()`` the manual
``POST /api/v1/scraping/jobs`` endpoint uses -- not a separate code path."""

from __future__ import annotations

from app.core.config import settings
from app.core.logging import get_logger
from app.orchestrator.job_manager import job_manager
from app.schemas.scraping import Platform, ScrapeJobRequest

_log = get_logger("google_news.scheduler")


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
