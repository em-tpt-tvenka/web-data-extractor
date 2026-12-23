"""Common provider interface (News Source Provider Manager / section 2 of
the News Intelligence spec). Every provider implements ``search_articles``,
``fetch_article_metadata`` and ``get_provider_status`` -- callers (the
adapter) never special-case a provider by name; a provider failure is
reported through its own status/warnings and never aborts the whole job."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date
from typing import Any


@dataclass
class ProviderArticle:
    """One raw, not-yet-deduplicated/classified article, normalized to a
    shape every downstream stage (dedup, classification, mapper) can read
    regardless of which provider produced it."""

    provider: str
    provider_article_id: str
    title: str
    snippet: str | None
    url: str | None
    source_name: str | None
    source_url: str | None
    published_at: str | None  # ISO 8601 UTC, or None if unavailable
    country: str | None = None
    language: str | None = None
    search_query: str = ""
    query_group: str = "general"
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProviderStatus:
    name: str
    available: bool
    reason: str
    mode: str = "none"  # e.g. "rss", "api", "not_configured"


class NewsProvider(ABC):
    name: str

    @abstractmethod
    def get_provider_status(self) -> ProviderStatus:
        """Whether this provider can actually be queried right now, and why
        not when it can't (missing credential, feature not yet connected,
        etc.) -- shown to the frontend's provider picker and recorded in
        every job's run_meta, so "not every provider ran" is never silent."""

    @abstractmethod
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
        """Run one query. Must never raise for a provider-side failure
        (timeout, malformed feed, rate limit) -- catch it, return ``[]``, and
        let the caller read the failure from ``get_provider_status()``/its
        own logging instead of losing the whole job."""
