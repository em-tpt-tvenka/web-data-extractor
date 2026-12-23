from __future__ import annotations

from typing import Any

from app.core import identifiers
from app.platforms.categories import RECORD_TYPE_MENTION, MentionKind, classify_mention
from app.platforms.common import (
    canonical_ids,
    clean_text,
    empty_campaign,
    infer_industry,
    now_iso,
    placeholder_tenant,
    sha_hash,
)
from app.processing.language import detect_language
from app.reporting.nlp.sentiment_classifier import classify as classify_sentiment
from app.schemas.record import (
    AuthorBlock,
    BrandEntity,
    CommercialBlock,
    ContentBlock,
    DeduplicationBlock,
    EntitiesBlock,
    LifecycleBlock,
    MetricsBlock,
    ProductAttributesBlock,
    ProductEntity,
    ProvenanceBlock,
    QualityBlock,
    RetailerEntity,
    SocialMentionRecord,
    SourceBlock,
    TaxonomyBlock,
)
from app.schemas.scraping import ScrapeJobRequest

PLATFORM = "google_news"
CONNECTOR_NAME = "google_news_connector"
CONNECTOR_VERSION = "2.0.0"
NORMALIZER_VERSION = "2.0.0"

_PROVIDER_MARKETPLACE = {
    "google_news": "news.google.com",
    "gdelt": "gdelt.org",
    "newsapi": "newsapi.org",
}


def _marketplace_for(article: dict[str, Any]) -> str:
    provider = article.get("provider") or "google_news"
    if provider == "publisher_rss":
        return article.get("source_url") or "publisher_rss"
    return _PROVIDER_MARKETPLACE.get(provider, provider)


def _entities_for(request: ScrapeJobRequest) -> EntitiesBlock:
    brand = request.search.brand
    product_name = request.search.product
    canon_id, variant_key = canonical_ids(brand, product_name, None, None)
    return EntitiesBlock(
        brands=[BrandEntity(brand_name=brand, brand_role="client")] if brand else [],
        products=(
            [ProductEntity(product_name=product_name, canonical_product_id=canon_id,
                           variant_key=variant_key)]
            if product_name else []
        ),
        retailer=RetailerEntity(),  # no retailer concept for news articles
    )


def _publisher_author(article: dict[str, Any]) -> AuthorBlock:
    """The article's publication (e.g. "Reuters") -- the news-domain
    counterpart of YouTube's channel-as-author. No follower/verification
    concept exists for a news outlet, so those stay null."""
    source_name = article.get("source_name")
    return AuthorBlock(
        source_author_id_hash=sha_hash(source_name) if source_name else None,
        display_name=source_name,
        author_type="publisher",
        profile_url=article.get("source_url"),
    )


def _article_record(
    article: dict[str, Any], request: ScrapeJobRequest, run_id: str,
) -> SocialMentionRecord:
    article_id = str(article.get("article_id") or "")
    title = clean_text(article.get("title"))
    snippet = clean_text(article.get("snippet"))
    body = snippet or title or ""
    scraped_at = now_iso()
    source_type, channel, content_type = classify_mention(MentionKind.NEWS_MENTION)
    sentiment = classify_sentiment(None, body)

    rec_id = identifiers.record_id(PLATFORM)
    return SocialMentionRecord(
        _id=rec_id,
        record_type=RECORD_TYPE_MENTION,
        tenant=placeholder_tenant(),
        source=SourceBlock(
            platform=PLATFORM,
            channel=channel,
            source_type=source_type,
            source_item_id=article_id,
            source_url=article.get("url"),
            published_at=article.get("published_at"),
            collected_at=scraped_at,
            marketplace=_marketplace_for(article),
            country_code=article.get("country"),
            # News Intelligence extras -- additive, SourceBlock allows extra
            # fields, so no schema change is needed to carry them.
            provider=article.get("provider"),
        ),
        content=ContentBlock(
            title=title,
            text=body,
            language=article.get("language") or detect_language(body),
            content_type=content_type,
            sentiment=sentiment,
        ),
        entities=_entities_for(request),
        taxonomy=TaxonomyBlock(
            industry=infer_industry(title or request.search.product or request.search.category or ""),
            category="news_media",
            product_type=request.search.product,
            mapping_method="search_derived",
            mapping_status="mapped",
        ),
        product_attributes=ProductAttributesBlock(),
        commercial=CommercialBlock(),
        metrics=MetricsBlock(),
        author=_publisher_author(article),
        location=None,
        campaign=empty_campaign(),
        deduplication=DeduplicationBlock(
            content_hash=identifiers.content_hash(PLATFORM, "article", article_id),
            canonical_record_id=rec_id,
            duplicate_status="unique",
            # Extras (DeduplicationBlock allows them): the dedup engine's own
            # canonical URL/fingerprints, so a later pass can match against
            # them without recomputing from the raw URL.
            canonical_url=article.get("canonical_url"),
            url_fingerprint=article.get("url_fingerprint"),
            title_fingerprint=article.get("title_fingerprint"),
            duplicate_folded_count=article.get("duplicate_folded_count", 0),
        ),
        provenance=ProvenanceBlock(
            collection_run_id=run_id,
            connector_name=CONNECTOR_NAME,
            connector_version=CONNECTOR_VERSION,
            normalizer_version=NORMALIZER_VERSION,
            ingestion_timestamp=now_iso(),
            search_queries=article.get("search_queries") or [],
            query_groups=article.get("query_groups") or [],
        ),
        quality=QualityBlock(
            # Extras (QualityBlock allows them): Relevance/Classification
            # Engine output, kept alongside the existing accept/reject flags.
            article_type=article.get("article_type"),
            relevance_score=article.get("relevance_score"),
            relevance_confidence=article.get("relevance_confidence"),
            relevance_reason=article.get("relevance_reason"),
        ),
        lifecycle=LifecycleBlock(first_seen_at=scraped_at, last_seen_at=scraped_at),
        review_summary=None,
        reviews=[],
    )


def build_records(
    article: dict[str, Any], request: ScrapeJobRequest, run_id: str,
) -> list[SocialMentionRecord]:
    """One record per news article -- no nested comments/reviews (none exist
    for a news feed item)."""
    return [_article_record(article, request, run_id)]
