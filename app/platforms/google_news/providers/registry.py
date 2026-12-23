from __future__ import annotations

from app.platforms.google_news.providers.base import NewsProvider, ProviderStatus
from app.platforms.google_news.providers.gdelt_provider import GdeltProvider
from app.platforms.google_news.providers.google_news_provider import GoogleNewsProvider
from app.platforms.google_news.providers.newsapi_provider import NewsApiProvider
from app.platforms.google_news.providers.publisher_rss_provider import PublisherRssProvider

_PROVIDERS: dict[str, NewsProvider] = {
    "google_news": GoogleNewsProvider(),
    "gdelt": GdeltProvider(),
    "newsapi": NewsApiProvider(),
    "publisher_rss": PublisherRssProvider(),
}


def get_provider(name: str) -> NewsProvider | None:
    return _PROVIDERS.get(name)


def iter_providers() -> list[NewsProvider]:
    return list(_PROVIDERS.values())


def available_providers() -> list[ProviderStatus]:
    """Every registered provider's live status -- used by both the frontend's
    provider picker (``/platforms/google_news/providers``) and every job's
    run_meta, so "this provider did not run" is never silent."""
    return [p.get_provider_status() for p in _PROVIDERS.values()]
