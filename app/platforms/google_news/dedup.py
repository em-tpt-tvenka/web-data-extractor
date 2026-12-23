"""Article Deduplication Engine.

Eliminates duplicates across queries, providers, country editions and
repeated scheduled runs: by provider-scoped article id, by a canonical-URL
fingerprint (tracking params stripped, host/path normalized), and by a
normalized title+publisher fingerprint for syndicated copies that use a
different URL. Never merges two articles just because their headlines are
superficially similar -- the title fingerprint requires an exact normalized
match, not fuzzy similarity.

Within-batch (one job's merged provider results) dedup happens here; the
adapter layer separately relies on Mongo upsert-by-``_id`` for cross-run
dedup of the *same* article id, and stores ``canonical_url``/fingerprints on
every stored row so a future richer cross-run/cross-provider pass has
something to match against."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from app.platforms.google_news.providers.base import ProviderArticle

_TRACKING_PREFIXES = ("utm_", "fbclid", "gclid", "ocid", "mc_cid", "mc_eid", "ref_src", "igshid")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def canonicalize_url(url: str | None) -> str | None:
    if not url:
        return None
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    if not parsed.netloc:
        return None
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = parsed.path.rstrip("/") or "/"
    query_pairs = sorted(
        (k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not any(k.lower().startswith(p) for p in _TRACKING_PREFIXES)
    )
    return urlunparse((parsed.scheme.lower() or "https", netloc, path, "", urlencode(query_pairs), ""))


def url_fingerprint(url: str | None) -> str | None:
    canon = canonicalize_url(url)
    return hashlib.sha256(canon.encode()).hexdigest() if canon else None


def title_fingerprint(title: str | None, source_name: str | None) -> str | None:
    norm_title = _NON_ALNUM.sub(" ", (title or "").lower()).strip()
    if not norm_title:
        return None
    norm_source = _NON_ALNUM.sub("", (source_name or "").lower())
    return hashlib.sha256(f"{norm_title}|{norm_source}".encode()).hexdigest()


@dataclass
class DedupedArticle:
    article: ProviderArticle
    canonical_url: str | None
    url_fp: str | None
    title_fp: str | None
    matched_queries: list[str] = field(default_factory=list)
    matched_groups: list[str] = field(default_factory=list)
    duplicate_count: int = 0  # how many later duplicates folded into this one


def dedupe(articles: list[ProviderArticle]) -> list[DedupedArticle]:
    """Keeps the first occurrence of each distinct article (by provider id,
    then canonical URL, then normalized title+publisher), folding every
    later duplicate's search query into the kept article's ``matched_queries``
    instead of discarding that match entirely."""
    by_provider_id: dict[tuple[str, str], DedupedArticle] = {}
    by_url: dict[str, DedupedArticle] = {}
    by_title: dict[str, DedupedArticle] = {}
    kept: list[DedupedArticle] = []

    for a in articles:
        url_fp = url_fingerprint(a.url)
        title_fp = title_fingerprint(a.title, a.source_name)
        provider_key = (a.provider, a.provider_article_id)

        existing = (
            by_provider_id.get(provider_key)
            or (by_url.get(url_fp) if url_fp else None)
            or (by_title.get(title_fp) if title_fp else None)
        )
        if existing is not None:
            existing.duplicate_count += 1
            if a.search_query and a.search_query not in existing.matched_queries:
                existing.matched_queries.append(a.search_query)
            if a.query_group not in existing.matched_groups:
                existing.matched_groups.append(a.query_group)
            continue

        d = DedupedArticle(
            article=a, canonical_url=canonicalize_url(a.url), url_fp=url_fp, title_fp=title_fp,
            matched_queries=[a.search_query] if a.search_query else [],
            matched_groups=[a.query_group],
        )
        by_provider_id[provider_key] = d
        if url_fp:
            by_url[url_fp] = d
        if title_fp:
            by_title[title_fp] = d
        kept.append(d)

    return kept
