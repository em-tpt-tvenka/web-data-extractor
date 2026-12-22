from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.core.periods import resolve_window
from app.platforms.base import PlatformAdapter, ScrapeResult
from app.platforms.common import country_code
from app.platforms.google_news import mapper
from app.platforms.google_news.engine import GoogleNewsEngine, GoogleNewsEngineConfig
from app.platforms.google_news.options import GoogleNewsOptions, config_schema
from app.schemas.config_schema import PlatformConfigSchema
from app.schemas.record import SocialMentionRecord
from app.schemas.scraping import ScrapeJobRequest

_log = get_logger("google_news.adapter")


def _build_query(request: ScrapeJobRequest) -> str:
    parts = [request.search.brand, request.search.product]
    parts.extend(request.search.keywords or [])
    return " ".join(p for p in parts if p).strip()


class GoogleNewsAdapter(PlatformAdapter):
    name = "google_news"

    def config_schema(self) -> PlatformConfigSchema:
        return config_schema()

    def validate_options(self, raw: dict[str, Any]) -> GoogleNewsOptions:
        return GoogleNewsOptions(**(raw or {}))

    async def scrape(
        self, request: ScrapeJobRequest, options: GoogleNewsOptions, run_id: str
    ) -> ScrapeResult:
        query = _build_query(request)
        if not query:
            return ScrapeResult(warnings=["google_news: no query terms (brand/product/keywords all empty)"])

        window_start, window_end = resolve_window(request.scraping_options.date_range)
        cfg = GoogleNewsEngineConfig(
            query=query,
            language=options.language or settings.google_news_language,
            country=(
                country_code(options.country or request.search.marketplace)
                or settings.google_news_country
            ),
            max_articles=options.max_articles or settings.google_news_max_articles,
            published_after=window_start,
            published_before=window_end,
            timeout_seconds=settings.google_news_timeout_seconds,
        )
        engine = GoogleNewsEngine(cfg)
        articles = await engine.run()

        return ScrapeResult(
            raw_products=articles,
            warnings=engine.warnings,
            run_meta={
                "mode": engine.mode,
                "query": query,
                "articles_fetched": len(articles),
                "api_calls": engine.api_calls,
            },
        )

    def to_records(
        self, result: ScrapeResult, request: ScrapeJobRequest, run_id: str
    ) -> list[SocialMentionRecord]:
        records: list[SocialMentionRecord] = []
        for article in result.raw_products:
            records.extend(mapper.build_records(article, request, run_id))
        return records
