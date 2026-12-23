"""Google News RSS search -- a public feed, no login and no API key, modeled
on ``app/platforms/youtube/engine.py``'s fetch-from-a-public-source shape but
far simpler: one HTTP GET, parsed with stdlib ``xml.etree.ElementTree``.
Scope is strictly title/snippet/source/date/link -- no article-body fetch."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Awaitable, Callable
from xml.etree import ElementTree

import httpx

from app.core.logging import get_logger

_log = get_logger("google_news.engine")

_BASE_URL = "https://news.google.com/rss/search"
_TAG_RE = re.compile(r"<[^>]+>")

HttpGet = Callable[[str, dict[str, str]], Awaitable[str]]


@dataclass
class GoogleNewsEngineConfig:
    query: str
    language: str = "en"
    country: str = "US"
    max_articles: int | None = None
    published_after: date | None = None
    published_before: date | None = None
    timeout_seconds: float = 20.0


def _strip_html(text: str | None) -> str:
    return _TAG_RE.sub("", text or "").strip()


def _parse_rfc822(value: str | None) -> str | None:
    """RSS ``pubDate`` (RFC 822, e.g. "Tue, 10 Dec 2024 08:00:00 GMT") -> ISO
    8601 UTC string, or ``None`` when unparseable -- never the raw string."""
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


class GoogleNewsEngine:
    def __init__(self, cfg: GoogleNewsEngineConfig, *, http_get: HttpGet | None = None) -> None:
        self.cfg = cfg
        self._http_get = http_get
        self.warnings: list[str] = []
        self.mode = "rss"
        self.api_calls = 0

    async def run(self) -> list[dict[str, Any]]:
        params = {
            "q": self.cfg.query,
            "hl": self.cfg.language,
            "gl": self.cfg.country,
            "ceid": f"{self.cfg.country}:{self.cfg.language}",
        }
        try:
            xml_text = await self._fetch(params)
        except Exception as exc:
            self.warnings.append(f"google_news: fetch failed: {exc}")
            _log.warning("event=google_news_fetch_failed query=%r error=%s", self.cfg.query, exc)
            return []

        items = self._parse(xml_text)
        items = self._filter_window(items)
        if self.cfg.max_articles:
            items = items[: self.cfg.max_articles]
        return items

    async def _fetch(self, params: dict[str, str]) -> str:
        self.api_calls += 1
        if self._http_get is not None:
            return await self._http_get(_BASE_URL, params)
        # Google News RSS redirects (302) before serving the feed; without
        # follow_redirects this silently returned an empty, unparseable body
        # on every real query (never surfaced because raise_for_status()
        # doesn't treat a 3xx as an error) -- the scraper looked like it was
        # working (no exception, a clean "0 articles" result) while never
        # actually returning a single real article.
        async with httpx.AsyncClient(timeout=self.cfg.timeout_seconds, follow_redirects=True) as client:
            resp = await client.get(_BASE_URL, params=params)
            resp.raise_for_status()
            return resp.text

    def _parse(self, xml_text: str) -> list[dict[str, Any]]:
        try:
            root = ElementTree.fromstring(xml_text)
        except ElementTree.ParseError as exc:
            self.warnings.append(f"google_news: failed to parse RSS feed: {exc}")
            return []

        items: list[dict[str, Any]] = []
        for item in root.findall("./channel/item"):
            title = _strip_html(item.findtext("title"))
            link = (item.findtext("link") or "").strip()
            guid = (item.findtext("guid") or link or title).strip()
            source_el = item.find("source")
            source_name = _strip_html(source_el.text) if source_el is not None else None
            source_url = source_el.get("url") if source_el is not None else None
            snippet = _strip_html(item.findtext("description"))
            published_at = _parse_rfc822(item.findtext("pubDate"))
            if not (title and guid):
                continue
            items.append({
                "article_id": guid,
                "title": title,
                "snippet": snippet,
                "url": link or None,
                "source_name": source_name or None,
                "source_url": source_url,
                "published_at": published_at,
            })
        return items

    def _filter_window(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not (self.cfg.published_after or self.cfg.published_before):
            return items
        out = []
        for it in items:
            pub = it.get("published_at")
            if pub is None:
                out.append(it)  # undated: kept, same policy as reviews/comments
                continue
            try:
                d = datetime.fromisoformat(pub).date()
            except ValueError:
                out.append(it)
                continue
            if self.cfg.published_after and d < self.cfg.published_after:
                continue
            if self.cfg.published_before and d > self.cfg.published_before:
                continue
            out.append(it)
        return out
