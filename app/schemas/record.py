from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.platforms.categories import is_social_platform
from app.schemas.history import LifecycleBlock
from app.schemas.offer import (
    AvailabilityBlock,
    CommercialBlock,
    DeliveryBlock,
    MoneyAmount,
    PaymentOptionsBlock,
    PriceBlock,
    PriceRangeBlock,
    PromotionBlock,
    WarrantyBlock,
)
from app.schemas.product import (
    BrandEntity,
    Capacity,
    EntitiesBlock,
    ProductAttributesBlock,
    ProductEntity,
    RetailerEntity,
    SocialUserEntity,
    TaxonomyBlock,
)
from app.schemas.review import (
    AuthorBlock,
    ContentBlock,
    EngagementMetric,
    LocationBlock,
    MediaItem,
    MetricsBlock,
    RatingMetric,
)

SCHEMA_VERSION = "1.0"

# Social-media platforms. Records from every other (e-commerce) platform leave
# out the social-only fields below - they are always empty there (no likes,
# shares, reposts, views, followers, hashtags or @mentions on a product page).
SOCIAL_PLATFORMS = frozenset({"instagram", "facebook", "youtube", "x", "twitter", "tiktok",
                              "linkedin", "reddit"})
SOCIAL_ONLY_FIELDS: tuple[tuple[str, str], ...] = (
    ("metrics", "engagement"),
    ("metrics", "author_followers"),
    ("metrics", "reach"),
    ("content", "hashtags"),
    ("content", "mentions"),
)


def is_social_platform(platform: str | None) -> bool:
    return (platform or "").lower() in SOCIAL_PLATFORMS

class TenantBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    tenant_id: str
    project_id: str | None = None
    report_scope_ids: list[str] = Field(default_factory=list)

class SourceBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    platform: str
    channel: str | None = None
    source_type: str | None = None
    source_item_id: str
    source_url: str | None = None
    parent_item_id: str | None = None
    published_at: str | None = None
    collected_at: str | None = None
    updated_at: str | None = None
    country_code: str | None = None
    marketplace: str | None = None

class CampaignBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    campaign_name: str | None = None
    campaign_type: str | None = None
    event_name: str | None = None
    campaign_id: str | None = None

class DeduplicationBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    content_hash: str | None = None
    duplicate_status: str = "unique"
    canonical_record_id: str | None = None
    duplicate_of: str | None = None

class ProvenanceBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    collection_run_id: str | None = None
    connector_name: str | None = None
    connector_version: str | None = None
    normalizer_version: str | None = None
    source_payload_ref: str | None = None
    ingestion_timestamp: str | None = None

class QualityBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: str = "accepted"
    is_valid: bool = True
    is_relevant: bool = True
    validation_errors: list[str] = Field(default_factory=list)
    missing_optional_fields: list[str] = Field(default_factory=list)

class SocialMentionRecord(BaseModel):
    id: str = Field(alias="_id")
    schema_version: str = SCHEMA_VERSION
    record_type: str = "social_mention"
    tenant: TenantBlock
    source: SourceBlock
    content: ContentBlock
    entities: EntitiesBlock
    taxonomy: TaxonomyBlock
    product_attributes: ProductAttributesBlock
    commercial: CommercialBlock
    metrics: MetricsBlock
    author: AuthorBlock
    location: LocationBlock | None = None
    campaign: CampaignBlock
    deduplication: DeduplicationBlock
    provenance: ProvenanceBlock
    quality: QualityBlock
    lifecycle: LifecycleBlock

    # Multi-platform product scrape extensions (reviews, review summary)
    review_summary: dict[str, Any] | None = None
    reviews: list[dict[str, Any]] = Field(default_factory=list)

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    def to_mongo(self) -> dict[str, Any]:
        d = self.model_dump(by_alias=True)
        if d.get("location") is None:
            d.pop("location", None)
        if not is_social_platform(self.source.platform):
            for block, field in SOCIAL_ONLY_FIELDS:
                if isinstance(d.get(block), dict):
                    d[block].pop(field, None)

        entities = d.get("entities") or {}
        platform = (d.get("source") or {}).get("platform")
        if is_social_platform(platform):
            entities.pop("retailer", None)
            if entities.get("user") is None:
                entities.pop("user", None)
            else:
                entities["user"] = {k: v for k, v in entities["user"].items() if v is not None}
            if entities.get("brands"):
                entities["brands"] = [{k: v for k, v in b.items() if v is not None} for b in entities["brands"]]
            if entities.get("products"):
                entities["products"] = [{k: v for k, v in p.items() if v is not None} for p in entities["products"]]

            # Drop e-commerce-only blocks from social-media payloads.
            for ecommerce_key in ("product_attributes", "commercial", "campaign", "review_summary"):
                d.pop(ecommerce_key, None)
            if not d.get("reviews"):
                d.pop("reviews", None)

            # Strip null fields inside nested blocks to keep social JSON compact.
            for blk in ("source", "content", "taxonomy", "author", "deduplication", "provenance"):
                if isinstance(d.get(blk), dict):
                    d[blk] = {k: v for k, v in d[blk].items() if v is not None}
            if isinstance(d.get("metrics"), dict):
                metrics = {k: v for k, v in d["metrics"].items() if v is not None}
                if isinstance(metrics.get("engagement"), dict):
                    metrics["engagement"] = {
                        k: v for k, v in metrics["engagement"].items() if v is not None
                    }
                d["metrics"] = metrics
        else:
            if entities.get("user") is None:
                entities.pop("user", None)

        return d

__all__ = [
    "SCHEMA_VERSION",
    "SOCIAL_PLATFORMS",
    "SOCIAL_ONLY_FIELDS",
    "is_social_platform",
    "MoneyAmount",
    "PriceBlock",
    "PriceRangeBlock",
    "PromotionBlock",
    "PaymentOptionsBlock",
    "AvailabilityBlock",
    "DeliveryBlock",
    "WarrantyBlock",
    "CommercialBlock",
    "BrandEntity",
    "ProductEntity",
    "RetailerEntity",
    "SocialUserEntity",
    "EntitiesBlock",
    "Capacity",
    "ProductAttributesBlock",
    "TaxonomyBlock",
    "MediaItem",
    "ContentBlock",
    "RatingMetric",
    "EngagementMetric",
    "MetricsBlock",
    "AuthorBlock",
    "LocationBlock",
    "LifecycleBlock",
    "TenantBlock",
    "SourceBlock",
    "CampaignBlock",
    "DeduplicationBlock",
    "ProvenanceBlock",
    "QualityBlock",
    "SocialMentionRecord",
]
