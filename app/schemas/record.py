from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.logging import get_logger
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
_log = get_logger("record")

# Standard social-mention output shape (the reference record agreed for social
# platforms). A record is projected onto it key-for-key: every key below is
# always present, in this order, and nothing outside it is emitted. ``None``
# marks a leaf (copied as-is, null when absent); a dict is a nested block; a
# one-item list is "a list of items shaped like this".
_MONEY = {"amount": None, "currency": None}
STANDARD_SOCIAL_RECORD: dict[str, Any] = {
    "_id": None,
    "schema_version": None,
    "record_type": None,
    "tenant": {"tenant_id": None, "project_id": None, "report_scope_ids": None},
    "source": {
        "platform": None, "channel": None, "source_type": None, "source_item_id": None,
        "source_url": None, "parent_item_id": None, "published_at": None,
        "collected_at": None, "updated_at": None, "country_code": None, "marketplace": None,
    },
    "content": {
        "title": None, "text": None, "language": None, "original_language": None,
        "content_type": None, "media": [{"media_type": None, "url": None}],
        # Speech in the post's videos (ElevenLabs speech-to-text, same entry
        # shape as Instagram): one entry per video, plus all text joined.
        "transcript": None,
        "transcripts": [{
            "video_index": None, "media_url": None, "provider": None, "status": None,
            "text": None, "language_code": None, "language_probability": None,
            "duration_seconds": None, "error": None,
        }],
        "hashtags": None, "mentions": None, "keywords": None,
        # Set the same way Instagram's mapper already sets ContentBlock.sentiment
        # (both models allow extra fields); kept here so it's never silently
        # dropped if Twitter's mapper starts setting it too.
        "sentiment": None,
    },
    "entities": {
        "brands": [{"brand_id": None, "brand_name": None, "brand_role": None}],
        "products": [{
            "product_id": None, "product_name": None, "sku": None, "model_number": None,
            "product_url": None, "canonical_product_id": None, "variant_key": None,
        }],
        "retailer": {"retailer_id": None, "retailer_name": None},
        # EntitiesBlock.user (SocialUserEntity) is the cross-platform field
        # collection_splitter._social_user_doc reads to populate social_users;
        # missing here, it was silently dropped for Twitter specifically (every
        # other social platform skips this fixed-template path entirely).
        "user": {
            "user_id": None, "username": None, "display_name": None, "user_type": None,
            "profile_url": None, "avatar_url": None, "follower_count": None,
            "verified": None, "bio": None, "location": None, "source_author_id_hash": None,
        },
    },
    "taxonomy": {
        "industry": None, "category": None, "subcategory": None, "product_type": None,
        "taxonomy_version": None, "mapping_method": None, "mapping_status": None,
    },
    "product_attributes": {
        "model_number": None, "model_name": None,
        "capacity": {"value": None, "unit": None},
        "color": None, "energy_rating": None, "highlights": None, "variants": None,
        "manufacturer": None, "specifications": None, "variant_details": None,
    },
    "commercial": {
        "price": {
            "listed_price": _MONEY, "selling_price": _MONEY, "original_price": _MONEY,
            "discount_amount": None, "discount_percentage": None, "price_type": None,
            "price_observed_at": None, "lowest_price_with_offers": _MONEY,
            "offer_discount_amount": None, "extra_discount_amount": None,
            "bank_offer_adjusted_price": _MONEY, "coupon_adjusted_price": _MONEY,
            "exchange_adjusted_price": _MONEY, "final_effective_price": _MONEY,
        },
        "price_range": {
            "minimum": None, "maximum": None, "currency": None,
            "period_start": None, "period_end": None,
        },
        "promotion": {
            "is_promotional": None, "promotion_type": None, "promotion_name": None,
            "coupon_available": None, "coupon_code": None,
        },
        "payment_options": {
            "emi_available": None, "no_cost_emi": None, "bank_offer_available": None,
            "exchange_offer_available": None, "cash_on_delivery": None,
        },
        "availability": {"status": None, "stock_quantity": None},
        "delivery": {
            "delivery_charge": _MONEY, "estimated_delivery_date": None, "delivery_type": None,
        },
        "warranty": {"duration_months": None, "warranty_type": None},
        "offers_detail": None,
    },
    "metrics": {
        "rating": {"value": None, "scale_min": None, "scale_max": None},
        "engagement": {
            "likes": None, "comments": None, "shares": None, "views": None, "reactions": None,
        },
        "helpful_votes": None, "review_count": None, "author_followers": None,
        "reach": None, "overall_rating": None, "total_ratings": None,
        "total_reviews": None, "rating_distribution": None,
    },
    "author": {
        "source_author_id_hash": None, "display_name": None, "author_type": None,
        "is_verified_purchase": None, "profile_url": None, "follower_count": None,
        "seller_rating": None, "badge": None, "location": None, "author_id": None,
        "username": None, "avatar_url": None, "verified": None,
    },
    "campaign": {
        "campaign_name": None, "campaign_type": None, "event_name": None, "campaign_id": None,
    },
    "deduplication": {
        "content_hash": None, "duplicate_status": None,
        "canonical_record_id": None, "duplicate_of": None,
    },
    "provenance": {
        "collection_run_id": None, "connector_name": None, "connector_version": None,
        "normalizer_version": None, "source_payload_ref": None, "ingestion_timestamp": None,
    },
    "quality": {
        "status": None, "is_valid": None, "is_relevant": None,
        "validation_errors": None, "missing_optional_fields": None,
    },
    "lifecycle": {"first_seen_at": None, "last_seen_at": None, "record_status": None},
    "review_summary": {
        "average_rating": None, "total_reviews": None, "total_ratings": None,
        "rating_breakdown": None, "aspect_ratings": None, "total_photo_count": None,
        "total_video_count": None, "recommended_count": None, "helpful_vote_count": None,
        "reviews_collected": None, "reviews_outside_date_range": None,
        "reviews_before_date_filter": None, "reviews_failed_mapping": None,
        "reviews_in_output": None, "date_window": None,
        "top_level_reviews": None, "replies": None, "comments_disabled": None,
    },
    "reviews": [{
        "reviewer_name": None, "rating": None, "title": None, "review_text": None,
        "verified_purchase": None, "posted_date": None, "posted_relative": None,
        "helpful_count": None, "review_id": None, "reviewer_location": None,
        "country_code": None, "variant": None, "sub_ratings": None, "images": None,
        "videos": None, "reviewer_id_hash": None, "parent_product_id": None,
        "variant_id": None, "platform_variant_id": None, "variant_name": None,
        "variant_attributes": None,
        "variant_mapping": {"status": None, "method": None, "confidence": None},
        "like_count": None, "comment_count": None, "repost_count": None,
        "view_count": None,
        # Per-comment sentiment/language (YouTube's embedded comment docs
        # already read these two keys off each review/reply dict -- present
        # here so a Twitter comment carrying them is never silently dropped).
        "sentiment": None, "language": None,
        "replies": [{
            "reply_id": None, "reply_author_name": None, "reply_author_username": None,
            "reply_text": None, "posted_date": None, "like_count": None,
            "comment_count": None, "repost_count": None, "view_count": None,
            "sentiment": None, "language": None,
        }],
    }],
}

# Leaves that are lists in the standard shape: an absent value becomes [] not null.
_LIST_LEAVES = {
    "report_scope_ids", "hashtags", "mentions", "keywords", "highlights", "variants",
    "variant_details", "validation_errors", "missing_optional_fields", "images", "videos",
}


def _project(
    template: Any, value: Any, key: str | None = None, path: str = "", dropped: list[str] | None = None,
) -> Any:
    if isinstance(template, dict):
        source = value if isinstance(value, dict) else {}
        if dropped is not None and isinstance(value, dict):
            for extra_key in value.keys() - template.keys():
                dropped.append(f"{path}.{extra_key}" if path else extra_key)
        return {
            k: _project(t, source.get(k), k, f"{path}.{k}" if path else k, dropped)
            for k, t in template.items()
        }
    if isinstance(template, list):
        items = value if isinstance(value, list) else []
        return [_project(template[0], item, None, f"{path}[]", dropped) for item in items]
    if value is None and key in _LIST_LEAVES:
        return []
    if value is None and key == "specifications":
        return {}
    return value


def project_standard_social_record(data: dict[str, Any]) -> dict[str, Any]:
    """Return ``data`` reshaped to exactly ``STANDARD_SOCIAL_RECORD``. Any key
    present in ``data`` but absent from the template is dropped by design
    (the template is a fixed, agreed output shape) -- but silently, with no
    trace, which is exactly how sentiment/language data would disappear if a
    mapper started setting a field the template doesn't yet list. Logged here
    instead, so that's caught immediately rather than discovered later as
    "missing data" with no indication of where it went."""
    dropped: list[str] = []
    result = _project(STANDARD_SOCIAL_RECORD, data, dropped=dropped)
    if dropped:
        _log.warning(
            "event=standard_record_fields_dropped record_id=%s platform=%s fields=%s",
            data.get("_id"), (data.get("source") or {}).get("platform"), sorted(set(dropped)),
        )
    return result


# Social-media platforms. Records from every other (e-commerce) platform leave
# out the social-only fields below - they are always empty there (no likes,
# shares, reposts, views, followers, hashtags or @mentions on a product page).
SOCIAL_PLATFORMS = frozenset({"instagram", "facebook", "youtube", "x", "twitter", "tiktok",
                              "linkedin", "reddit", "google_news"})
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
        if (d.get("source") or {}).get("platform") == "twitter":
            # Twitter exports the agreed standard social shape key-for-key.
            return project_standard_social_record(d)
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

            # "campaign" is unused by every current social mapper (always an
            # empty CampaignBlock) -- dropped to keep social JSON compact.
            # product_attributes/commercial/review_summary/reviews are kept
            # (previously always popped except for Instagram's review_summary):
            # Instagram/YouTube mappers populate these inside an otherwise
            # "social" record, and callers expect them -- like every field in
            # source/content/taxonomy/author/metrics/deduplication/provenance --
            # to always be present rather than silently disappear.
            d.pop("campaign", None)
        else:
            if entities.get("user") is None:
                entities.pop("user", None)

        return d

__all__ = [
    "SCHEMA_VERSION",
    "STANDARD_SOCIAL_RECORD",
    "project_standard_social_record",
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
