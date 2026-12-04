from __future__ import annotations

import re
from datetime import datetime, timezone

from app.core import identifiers
from app.processing.language import detect_language
from app.schemas.record import (
    AuthorBlock,
    CampaignBlock,
    CommercialBlock,
    ContentBlock,
    DeduplicationBlock,
    EntitiesBlock,
    EngagementMetric,
    LifecycleBlock,
    MediaItem,
    MetricsBlock,
    ProductEntity,
    ProvenanceBlock,
    QualityBlock,
    SocialMentionRecord,
    SourceBlock,
    TaxonomyBlock,
    TenantBlock,
)
from app.schemas.scraping import ScrapeJobRequest

PLATFORM = "twitter"
_UNASSIGNED = "__unassigned__"


def build_records(posts: list[dict], request: ScrapeJobRequest, run_id: str) -> list[SocialMentionRecord]:
    records: list[SocialMentionRecord] = []
    now = datetime.now(timezone.utc).isoformat()
    for post in posts:
        text = post["text"]
        post_id = str(post["post_id"])
        record_id = identifiers.record_id(PLATFORM)
        content_hash = identifiers.content_hash(PLATFORM, post_id)
        media = [MediaItem(media_type="image", url=url) for url in post.get("images", [])]
        media.extend(MediaItem(media_type="video", url=url) for url in post.get("videos", []))
        engagement = post.get("engagement", {})
        records.append(
            SocialMentionRecord(
                _id=record_id,
                tenant=TenantBlock(tenant_id=_UNASSIGNED, project_id=_UNASSIGNED),
                source=SourceBlock(
                    platform=PLATFORM,
                    channel="social_media",
                    source_type="tweet",
                    source_item_id=post_id,
                    source_url=post.get("url"),
                    published_at=post.get("published_at"),
                    collected_at=now,
                    marketplace=request.search.marketplace,
                ),
                content=ContentBlock(
                    text=text,
                    language=detect_language(text),
                    original_language=detect_language(text),
                    content_type="social_post",
                    media=media,
                    hashtags=re.findall(r"(?<!\w)#\w+", text),
                    mentions=re.findall(r"(?<!\w)@\w+", text),
                    product_urls=post.get("product_urls", []),
                ),
                entities=EntitiesBlock(
                    products=[ProductEntity(product_name=request.search.product)]
                    if request.search.product else [],
                ),
                taxonomy=TaxonomyBlock(
                    industry="Social Media",
                    category=request.search.product,
                    mapping_method="search_derived",
                    mapping_status="mapped",
                ),
                product_attributes={},
                commercial=CommercialBlock(),
                metrics=MetricsBlock(
                    engagement=EngagementMetric(
                        likes=engagement.get("likes"),
                        comments=engagement.get("comments"),
                        shares=engagement.get("shares"),
                        views=engagement.get("views"),
                    )
                ),
                author=AuthorBlock(
                    source_author_id_hash=identifiers.content_hash(post.get("author_handle") or ""),
                    display_name=post.get("author_name"),
                    author_type="social_user",
                    profile_url=post.get("author_url"),
                ),
                campaign=CampaignBlock(),
                deduplication=DeduplicationBlock(
                    content_hash=content_hash,
                    canonical_record_id=record_id,
                ),
                provenance=ProvenanceBlock(
                    collection_run_id=run_id,
                    connector_name="twitter_connector",
                    connector_version="1.0.0",
                    normalizer_version="1.0.0",
                    ingestion_timestamp=now,
                ),
                quality=QualityBlock(),
                lifecycle=LifecycleBlock(first_seen_at=now, last_seen_at=now),
            )
        )
    return records
