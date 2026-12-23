"""Google News RSS provider -- runs by default alongside GDELT (see
``gdelt_provider.py``), both free and credential-free. Wraps the existing,
unmodified ``GoogleNewsEngine`` (one HTTP GET per query, stdlib XML parsing)
behind the common ``NewsProvider`` interface, and adds a small retry/backoff
layer the bare engine never had."""

from __future__ import annotations

import asyncio
from datetime import date

from app.core.logging import get_logger
from app.platforms.google_news.engine import GoogleNewsEngine, GoogleNewsEngineConfig
from app.platforms.google_news.providers.base import NewsProvider, ProviderArticle, ProviderStatus

_log = get_logger("google_news.provider")

_MAX_ATTEMPTS = 3
_BACKOFF_SECONDS = 1.5


class GoogleNewsProvider(NewsProvider):
    name = "google_news"

    def get_provider_status(self) -> ProviderStatus:
        return ProviderStatus(
            name=self.name, available=True, mode="rss",
            reason="Public RSS feed, no credentials required.",
        )

    async def search_articles(
        self,
        query: str,
        *,
        group: str,
        language: str,
        country: str,
        max_results: int | None,
        published_after: date | None,
        published_before: date | None,
        timeout_seconds: float,
    ) -> list[ProviderArticle]:
        cfg = GoogleNewsEngineConfig(
            query=query, language=language, country=country,
            max_articles=max_results, published_after=published_after,
            published_before=published_before, timeout_seconds=timeout_seconds,
        )
        last_warning: str | None = None
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            engine = GoogleNewsEngine(cfg)
            raw = await engine.run()
            if raw or not engine.warnings:
                if engine.warnings:
                    _log.info("event=google_news_query_empty query=%r warnings=%s",
                               query, engine.warnings)
                return [
                    ProviderArticle(
                        provider=self.name,
                        provider_article_id=str(a["article_id"]),
                        title=a["title"],
                        snippet=a.get("snippet"),
                        url=a.get("url"),
                        source_name=a.get("source_name"),
                        source_url=a.get("source_url"),
                        published_at=a.get("published_at"),
                        country=country,
                        language=language,
                        search_query=query,
                        query_group=group,
                    )
                    for a in raw
                ]
            last_warning = engine.warnings[-1]
            if attempt < _MAX_ATTEMPTS:
                await asyncio.sleep(_BACKOFF_SECONDS * attempt)
        _log.warning("event=google_news_query_failed query=%r attempts=%d last_warning=%s",
                     query, _MAX_ATTEMPTS, last_warning)
        return []
