from __future__ import annotations

import asyncio
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.core.periods import resolve_window
from app.platforms.base import PlatformAdapter, ScrapeResult
from app.platforms.common import country_code
from app.platforms.google_news import mapper
from app.platforms.google_news.classifier import classify
from app.platforms.google_news.dedup import DedupedArticle, dedupe
from app.platforms.google_news.options import GoogleNewsOptions, config_schema
from app.platforms.google_news.providers.base import ProviderArticle
from app.platforms.google_news.providers.registry import available_providers, get_provider
from app.platforms.google_news.query_generator import generate_queries
from app.schemas.config_schema import PlatformConfigSchema
from app.schemas.record import SocialMentionRecord
from app.schemas.scraping import ScrapeJobRequest

_log = get_logger("google_news.adapter")


def _query_terms(request: ScrapeJobRequest) -> list[str]:
    terms = [request.search.brand, request.search.product, request.search.category]
    terms.extend(request.search.keywords or [])
    terms.extend(request.search.competitors or [])
    return [t for t in terms if t]


class GoogleNewsAdapter(PlatformAdapter):
    name = "google_news"

    def config_schema(self) -> PlatformConfigSchema:
        return config_schema()

    def validate_options(self, raw: dict[str, Any]) -> GoogleNewsOptions:
        return GoogleNewsOptions(**(raw or {}))

    async def scrape(
        self, request: ScrapeJobRequest, options: GoogleNewsOptions, run_id: str
    ) -> ScrapeResult:
        search = request.search
        depth = options.search_depth or settings.news_default_search_depth
        max_queries = options.max_queries or settings.news_max_queries_per_job
        max_total = options.max_total_articles or settings.news_max_total_articles
        enable_dedup = (
            settings.news_dedup_enabled if options.enable_dedup is None else options.enable_dedup
        )
        enable_classification = (
            settings.news_classification_enabled
            if options.enable_classification is None else options.enable_classification
        )
        language = options.language or settings.google_news_language
        country = country_code(options.country or search.marketplace) or settings.google_news_country
        max_articles_per_query = options.max_articles or settings.google_news_max_articles
        window_start, window_end = resolve_window(request.scraping_options.date_range)

        variants = generate_queries(
            brand=search.brand, product=search.product, category=search.category,
            keywords=search.keywords, competitors=search.competitors,
            depth=depth, max_queries=max_queries,
        )
        if not variants:
            return ScrapeResult(
                warnings=["google_news: no query terms (brand/product/category/keywords all empty)"],
            )

        provider_statuses = {p.name: p for p in available_providers()}
        requested_providers = options.providers or ["google_news", "gdelt"]
        enabled_providers = [
            name for name in requested_providers
            if provider_statuses.get(name) and provider_statuses[name].available
        ]
        if not enabled_providers:
            # Safety net only (e.g. every requested provider name was
            # unrecognized): fall back to whatever is actually available
            # rather than hardcoding one provider's name here too.
            enabled_providers = [name for name, s in provider_statuses.items() if s.available]

        queries_executed = 0
        queries_failed = 0
        raw_articles: list[ProviderArticle] = []
        warnings: list[str] = []

        async def _run_one(variant, provider_name: str) -> list[ProviderArticle]:
            provider = get_provider(provider_name)
            if provider is None:
                return []
            try:
                return await provider.search_articles(
                    variant.query, group=variant.group, language=language, country=country,
                    max_results=max_articles_per_query,
                    published_after=window_start, published_before=window_end,
                    timeout_seconds=settings.google_news_timeout_seconds,
                )
            except Exception as exc:  # a provider failure must never kill the job
                _log.warning("event=news_provider_query_failed provider=%s query=%r error=%s",
                             provider_name, variant.query, exc)
                return None  # type: ignore[return-value]

        tasks = [
            (variant, provider_name, _run_one(variant, provider_name))
            for variant in variants for provider_name in enabled_providers
        ]
        results = await asyncio.gather(*(t[2] for t in tasks))
        for (variant, provider_name, _), result in zip(tasks, results):
            if result is None:
                queries_failed += 1
                warnings.append(f"{provider_name}: query failed: {variant.query!r}")
                continue
            queries_executed += 1
            raw_articles.extend(result)

        total_results = len(raw_articles)
        if enable_dedup:
            deduped = dedupe(raw_articles)
        else:
            # Explicitly disabled for this job: keep every result as its own
            # row instead of folding duplicates into one.
            deduped = [
                DedupedArticle(
                    article=a, canonical_url=None, url_fp=None, title_fp=None,
                    matched_queries=[a.search_query] if a.search_query else [],
                    matched_groups=[a.query_group],
                )
                for a in raw_articles
            ]
        duplicate_count = total_results - len(deduped)

        terms = _query_terms(request)
        enriched: list[dict[str, Any]] = []
        relevant_count = 0
        for d in deduped:
            a = d.article
            if enable_classification:
                c = classify(a.title, a.snippet, terms)
                article_type, confidence = c.article_type, c.confidence
                relevance_score, relevance_reason = c.relevance_score, c.relevance_reason
            else:
                article_type, confidence = "unclassified", "low"
                relevance_score, relevance_reason = 1.0, "classification disabled for this job"
            if relevance_score >= 0.3:
                relevant_count += 1
            enriched.append({
                "article_id": f"{a.provider}:{a.provider_article_id}",
                "provider": a.provider,
                "title": a.title,
                "snippet": a.snippet,
                "url": a.url,
                "canonical_url": d.canonical_url,
                "url_fingerprint": d.url_fp,
                "title_fingerprint": d.title_fp,
                "source_name": a.source_name,
                "source_url": a.source_url,
                "published_at": a.published_at,
                "country": a.country,
                "language": a.language,
                "search_queries": d.matched_queries,
                "query_groups": d.matched_groups,
                "duplicate_folded_count": d.duplicate_count,
                "article_type": article_type,
                "relevance_confidence": confidence,
                "relevance_score": relevance_score,
                "relevance_reason": relevance_reason,
            })

        enriched.sort(key=lambda x: x["relevance_score"], reverse=True)
        truncated = len(enriched) - max_total if len(enriched) > max_total else 0
        enriched = enriched[:max_total]
        enriched.sort(key=lambda x: x["published_at"] or "", reverse=True)

        return ScrapeResult(
            raw_products=enriched,
            warnings=warnings,
            run_meta={
                "mode": "news_intelligence",
                "queries_generated": len(variants),
                "queries_executed": queries_executed,
                "queries_failed": queries_failed,
                "providers_requested": requested_providers,
                "providers_enabled": enabled_providers,
                "provider_status": {
                    name: {"available": s.available, "reason": s.reason, "mode": s.mode}
                    for name, s in provider_statuses.items()
                },
                "total_results": total_results,
                "unique_articles": len(deduped) if enable_dedup else total_results,
                "duplicate_articles": duplicate_count if enable_dedup else 0,
                "relevant_articles": relevant_count,
                "articles_truncated_for_max_total": truncated,
                "search_depth": depth,
                "coverage_note": (
                    "Coverage reflects only the providers listed in providers_enabled; "
                    "this is not a claim of complete internet news coverage."
                ),
            },
        )

    def to_records(
        self, result: ScrapeResult, request: ScrapeJobRequest, run_id: str
    ) -> list[SocialMentionRecord]:
        records: list[SocialMentionRecord] = []
        for article in result.raw_products:
            records.extend(mapper.build_records(article, request, run_id))
        return records
