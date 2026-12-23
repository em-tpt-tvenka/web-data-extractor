"""News Source Provider Manager: a common interface every news provider
implements, so adding a provider later never requires redesigning the
adapter/query-generation/dedup layers above it. Google News and GDELT (both
free, no credential needed) run together by default; NewsAPI and Publisher
RSS ship as real classes behind the same interface, each honestly reporting
itself unavailable until an operator supplies a credential/feed URL."""

from app.platforms.google_news.providers.base import NewsProvider, ProviderArticle, ProviderStatus
from app.platforms.google_news.providers.registry import available_providers, get_provider, iter_providers

__all__ = [
    "NewsProvider",
    "ProviderArticle",
    "ProviderStatus",
    "available_providers",
    "get_provider",
    "iter_providers",
]
