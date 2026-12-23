"""GDELT provider -- live, enabled by default alongside Google News.

GDELT's DOC 2.0 API (``api.gdeltproject.org/api/v2/doc/doc``) needs no API
key and is free, so it runs together with Google News for every job rather
than as a separate opt-in path (both results are merged and deduplicated by
the same engine -- see ``app.platforms.google_news.dedup``).

The DOC 2.0 API asks clients to keep to one request per 5 seconds; a faster
request observed directly during development came back ``HTTP 429`` with
that exact message in a plain-text (non-JSON) body. ``_min_interval`` below
serializes this provider's own requests against that limit so a job with
several query variants never floods it; a 429 that still gets through is
retried with backoff, and a persistent failure is recorded as a warning and
returns ``[]`` for that one query -- it never aborts the job.

GDELT's JSON article objects carry no description/snippet field (title,
url, domain, publish date, language, source country only), so every GDELT
article is necessarily metadata-only -- the existing relevance/classification
engine already treats a missing snippet as lower-confidence, with no
special-casing needed here."""

from __future__ import annotations

import asyncio
import time
from datetime import date, datetime, timezone

import httpx

from app.core.config import settings
from app.core.logging import get_logger
from app.platforms.google_news.providers.base import NewsProvider, ProviderArticle, ProviderStatus

_log = get_logger("google_news.gdelt")

_BASE_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
_MAX_ATTEMPTS = 3


def _to_gdelt_datetime(d: date | None, *, end_of_day: bool) -> str | None:
    if d is None:
        return None
    t = "235959" if end_of_day else "000000"
    return f"{d.strftime('%Y%m%d')}{t}"


def _parse_seendate(value: str | None) -> str | None:
    """GDELT's ``seendate`` is ``YYYYMMDDHHMMSSZ`` (sometimes without the
    trailing Z) -- never the raw string if it doesn't parse."""
    if not value:
        return None
    raw = value.rstrip("Z")
    try:
        dt = datetime.strptime(raw, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return dt.isoformat()


class GdeltProvider(NewsProvider):
    name = "gdelt"

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._last_request_monotonic: float | None = None

    def get_provider_status(self) -> ProviderStatus:
        if not settings.gdelt_enabled:
            return ProviderStatus(
                name=self.name, available=False, mode="not_configured",
                reason="GDELT is disabled (GDELT_ENABLED=false).",
            )
        return ProviderStatus(
            name=self.name, available=True, mode="api",
            reason="Free public DOC 2.0 API, no credentials required. "
                   "Metadata-only (no article snippet is ever returned by GDELT).",
        )

    async def _throttled_get(self, params: dict, timeout_seconds: float) -> httpx.Response:
        async with self._lock:
            if self._last_request_monotonic is not None:
                elapsed = time.monotonic() - self._last_request_monotonic
                wait = settings.gdelt_min_request_interval_seconds - elapsed
                if wait > 0:
                    await asyncio.sleep(wait)
            async with httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=True) as client:
                resp = await client.get(_BASE_URL, params=params)
            self._last_request_monotonic = time.monotonic()
            return resp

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
        if not settings.gdelt_enabled:
            return []
        params = {
            "query": query,
            "mode": "artlist",
            "format": "json",
            "maxrecords": str(min(max_results or 50, 250)),
            "sort": "datedesc",
        }
        start = _to_gdelt_datetime(published_after, end_of_day=False)
        end = _to_gdelt_datetime(published_before, end_of_day=True)
        if start:
            params["startdatetime"] = start
        if end:
            params["enddatetime"] = end

        last_error: str | None = None
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                resp = await self._throttled_get(params, timeout_seconds)
            except Exception as exc:
                last_error = str(exc)
                _log.warning("event=gdelt_request_failed query=%r error=%s", query, exc)
                break
            if resp.status_code == 429:
                last_error = "rate limited (429)"
                if attempt < _MAX_ATTEMPTS:
                    await asyncio.sleep(settings.gdelt_min_request_interval_seconds)
                continue
            if resp.status_code != 200:
                last_error = f"HTTP {resp.status_code}"
                break
            try:
                data = resp.json()
            except ValueError:
                # GDELT returns a plain-text error body (not JSON) for some
                # failures (malformed query, maintenance) -- never crash on it.
                last_error = f"non-JSON response: {resp.text[:200]!r}"
                break
            articles = data.get("articles") or []
            out: list[ProviderArticle] = []
            for a in articles:
                url = a.get("url")
                title = a.get("title")
                if not (url and title):
                    continue
                out.append(ProviderArticle(
                    provider=self.name,
                    provider_article_id=url,
                    title=title,
                    snippet=None,  # GDELT's DOC API never returns a snippet/description
                    url=url,
                    source_name=a.get("domain"),
                    source_url=f"https://{a['domain']}" if a.get("domain") else None,
                    published_at=_parse_seendate(a.get("seendate")),
                    country=a.get("sourcecountry") or country,
                    language=a.get("language") or language,
                    search_query=query,
                    query_group=group,
                ))
            return out

        _log.warning("event=gdelt_query_failed query=%r attempts=%d last_error=%s",
                     query, _MAX_ATTEMPTS, last_error)
        return []
