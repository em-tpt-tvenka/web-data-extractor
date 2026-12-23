"""Publisher RSS/Atom provider -- fetches operator-configured feed URLs
(``settings.publisher_rss_feed_urls``, comma-separated; never a brand/
product/category list) and keeps entries that mention the query's terms.
Unlike a search API, a feed can't be "searched" server-side, so this
provider fetches each configured feed and filters its entries locally by
simple case-insensitive term containment against the query string -- the
same per-query contract every other provider honors, just evaluated
client-side. SSRF-validated (http/https + public IP only) before every
fetch; one feed's failure (timeout, malformed XML, blocked URL) is recorded
as a warning and never aborts the others."""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree

import httpx

from app.core.config import settings
from app.core.logging import get_logger
from app.platforms.google_news.providers.base import NewsProvider, ProviderArticle, ProviderStatus
from app.platforms.google_news.url_safety import is_safe_feed_url

_log = get_logger("google_news.publisher_rss")
_TAG_RE = re.compile(r"<[^>]+>")


def _feed_urls() -> list[str]:
    return [u.strip() for u in (settings.publisher_rss_feed_urls or "").split(",") if u.strip()]


def _strip_html(text: str | None) -> str:
    return _TAG_RE.sub("", text or "").strip()


def _parse_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _entries(xml_text: str) -> list[dict]:
    """Supports both RSS 2.0 (``channel/item``) and Atom (``entry``)."""
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        return []

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    out: list[dict] = []
    for item in root.findall("./channel/item"):
        link = (item.findtext("link") or "").strip()
        guid = (item.findtext("guid") or link or item.findtext("title") or "").strip()
        out.append({
            "id": guid,
            "title": _strip_html(item.findtext("title")),
            "snippet": _strip_html(item.findtext("description")),
            "url": link or None,
            "published_at": _parse_date(item.findtext("pubDate")),
        })
    for entry in root.findall("atom:entry", ns):
        link_el = entry.find("atom:link", ns)
        link = link_el.get("href") if link_el is not None else None
        guid = (entry.findtext("atom:id", default="", namespaces=ns) or link
                or entry.findtext("atom:title", default="", namespaces=ns) or "").strip()
        out.append({
            "id": guid,
            "title": _strip_html(entry.findtext("atom:title", default="", namespaces=ns)),
            "snippet": _strip_html(entry.findtext("atom:summary", default="", namespaces=ns)),
            "url": link,
            "published_at": _parse_date(entry.findtext("atom:updated", default="", namespaces=ns)),
        })
    return out


class PublisherRssProvider(NewsProvider):
    name = "publisher_rss"

    def get_provider_status(self) -> ProviderStatus:
        feeds = _feed_urls()
        if not feeds:
            return ProviderStatus(
                name=self.name, available=False, mode="not_configured",
                reason="No feeds configured (PUBLISHER_RSS_FEED_URLS is empty).",
            )
        return ProviderStatus(
            name=self.name, available=True, mode="rss",
            reason=f"{len(feeds)} configured feed(s).",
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
        feeds = _feed_urls()
        if not feeds:
            return []
        terms = [t.lower() for t in query.split() if len(t) > 2]
        out: list[ProviderArticle] = []
        async with httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=True) as client:
            for feed_url in feeds:
                ok, reason = is_safe_feed_url(feed_url)
                if not ok:
                    _log.warning("event=publisher_rss_blocked url=%r reason=%s", feed_url, reason)
                    continue
                try:
                    resp = await client.get(feed_url)
                    resp.raise_for_status()
                except Exception as exc:
                    _log.warning("event=publisher_rss_fetch_failed url=%r error=%s", feed_url, exc)
                    continue
                for e in _entries(resp.text):
                    if not (e["id"] and e["title"]):
                        continue
                    hay = f"{e['title']} {e['snippet']}".lower()
                    if terms and not any(t in hay for t in terms):
                        continue
                    pub = e.get("published_at")
                    if pub and (published_after or published_before):
                        try:
                            d = datetime.fromisoformat(pub).date()
                            if published_after and d < published_after:
                                continue
                            if published_before and d > published_before:
                                continue
                        except ValueError:
                            pass
                    out.append(ProviderArticle(
                        provider=self.name,
                        provider_article_id=e["id"],
                        title=e["title"],
                        snippet=e.get("snippet"),
                        url=e.get("url"),
                        source_name=feed_url,
                        source_url=feed_url,
                        published_at=pub,
                        country=country,
                        language=language,
                        search_query=query,
                        query_group=group,
                    ))
        if max_results:
            out = out[:max_results]
        return out
