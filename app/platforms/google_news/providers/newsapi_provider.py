"""NewsAPI provider -- optional, credential-gated, interface-complete stub.

NewsAPI (newsapi.org) requires a registered API key and has subscription-tier
rate limits/restrictions (section 2 of the spec: "never assume full article
text available", "respect rate limits"). No key is configured in this
environment (``settings.newsapi_api_key``), so this provider honestly
reports itself unavailable rather than fabricating results. Once an operator
sets NEWSAPI_API_KEY, implementing the HTTP call inside ``search_articles``
is the only change needed -- it already sits behind the same interface the
adapter/query-generator/dedup/classification layers use for every provider."""

from __future__ import annotations

from datetime import date

from app.core.config import settings
from app.platforms.google_news.providers.base import NewsProvider, ProviderArticle, ProviderStatus


class NewsApiProvider(NewsProvider):
    name = "newsapi"

    def get_provider_status(self) -> ProviderStatus:
        if not settings.newsapi_api_key:
            return ProviderStatus(
                name=self.name, available=False, mode="not_configured",
                reason="NEWSAPI_API_KEY is not set -- this provider requires a "
                       "registered newsapi.org credential and is never enabled "
                       "by default.",
            )
        return ProviderStatus(
            name=self.name, available=False, mode="not_configured",
            reason="NEWSAPI_API_KEY is set, but the newsapi.org HTTP call itself "
                   "is not yet implemented -- no live articles will be returned.",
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
        return []
