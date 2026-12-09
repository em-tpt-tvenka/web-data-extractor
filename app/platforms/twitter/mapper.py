"""Map scraped X/Twitter posts onto the standard social-mention record.

Only values X actually shows are filled in; everything the platform does not
expose (ratings, prices on most posts, variants, ...) stays null. The exact
output key set is enforced by ``SocialMentionRecord.to_mongo`` via
``STANDARD_SOCIAL_RECORD``.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone

from app.core import identifiers
from app.core.logging import get_logger
from app.core.periods import in_window, resolve_window
from app.platforms.common import canonical_ids, infer_industry
from app.processing.language import detect_language
from app.schemas.record import (
    AuthorBlock,
    BrandEntity,
    CampaignBlock,
    Capacity,
    CommercialBlock,
    ContentBlock,
    DeduplicationBlock,
    EntitiesBlock,
    EngagementMetric,
    LifecycleBlock,
    MediaItem,
    MetricsBlock,
    MoneyAmount,
    PriceBlock,
    ProductAttributesBlock,
    ProductEntity,
    ProvenanceBlock,
    QualityBlock,
    RetailerEntity,
    SocialMentionRecord,
    SourceBlock,
    TaxonomyBlock,
    TenantBlock,
)
from app.schemas.scraping import ScrapeJobRequest

PLATFORM = "twitter"
CONNECTOR_NAME = "twitter_connector"
CONNECTOR_VERSION = "1.0.0"
NORMALIZER_VERSION = "1.0.0"
_UNASSIGNED = "__unassigned__"
_log = get_logger("twitter.mapper")


def _utc_iso(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _relative(posted_at: str | None, now: datetime) -> str | None:
    """Relative age as X/YouTube display it ("3 hours ago", "1 day ago")."""
    if not posted_at:
        return None
    try:
        then = datetime.fromisoformat(posted_at)
    except ValueError:
        return None
    seconds = max(0, int((now - then).total_seconds()))
    for unit, size in (("year", 31_536_000), ("month", 2_592_000), ("week", 604_800),
                       ("day", 86_400), ("hour", 3_600), ("minute", 60)):
        if seconds >= size:
            n = seconds // size
            return f"{n} {unit}{'s' if n != 1 else ''} ago"
    return "just now"


def _sha(value: str | None) -> str | None:
    return hashlib.sha256(value.encode("utf-8")).hexdigest() if value else None


def _handle(value: str | None) -> str | None:
    value = (value or "").strip().lstrip("@")
    return f"@{value}" if value else None


def _contains_phrase(text: str, phrase: str | None) -> bool:
    return bool(phrase and re.search(rf"(?<!\w){re.escape(phrase.strip())}(?!\w)", text, re.I))


def _matching_product_name(post: dict, request: ScrapeJobRequest, match_text: str) -> str | None:
    candidates = [
        *post.get("matched_product_terms", []),
        request.search.product,
        *request.search.keywords,
    ]
    for candidate in candidates:
        if _contains_phrase(match_text, str(candidate)):
            return str(candidate)
    return request.search.product or None


def _reviews(post: dict, post_id: str, window, now: datetime) -> tuple[list[dict], dict]:
    """Replies to the post in the standard review shape, plus counts for the summary."""
    out: list[dict] = []
    seen: set[str] = set()
    before_filter = 0
    outside = 0
    top_level = 0
    for reply in post.get("comments") or []:
        reply_id = str(reply.get("review_id") or "")
        if not reply_id or reply_id == post_id or reply_id in seen:
            continue
        seen.add(reply_id)
        before_filter += 1
        posted_at = _utc_iso(reply.get("posted_at"))
        posted_day = datetime.fromisoformat(posted_at).date() if posted_at else None
        if not in_window(posted_day, window):
            outside += 1
            continue
        parent_id = str(reply.get("parent_id") or "")
        if not parent_id or parent_id == post_id:
            top_level += 1
        out.append({
            "reviewer_name": _handle(reply.get("author_handle")),
            "rating": None,
            "title": None,
            "review_text": reply.get("review_text") or None,
            "verified_purchase": None,
            "posted_date": posted_at[:10] if posted_at else None,
            "posted_relative": _relative(posted_at, now),
            "helpful_count": reply.get("like_count"),
            "review_id": reply_id,
            "reviewer_location": reply.get("author_location") or None,
            "country_code": None,
            "variant": None,
            "sub_ratings": None,
            "images": list(reply.get("images") or []),
            "videos": list(reply.get("videos") or []),
            "reviewer_id_hash": _sha(reply.get("author_user_id") or reply.get("author_handle")),
            "parent_product_id": None,
            "variant_id": None,
            "platform_variant_id": None,
            "variant_name": None,
            "variant_attributes": None,
            "variant_mapping": {"status": None, "method": None, "confidence": None},
        })
    counts = {
        "before_filter": before_filter,
        "outside": outside,
        "top_level": top_level,
    }
    return out, counts


def build_records(
    posts: list[dict], request: ScrapeJobRequest, run_id: str
) -> list[SocialMentionRecord]:
    records: list[SocialMentionRecord] = []
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    window = resolve_window(request.scraping_options.date_range)
    date_window = request.scraping_options.date_range.type.value
    options = request.options_for_platform()

    for post in posts:
        post_id = str(post.get("post_id") or "")
        conversation_id = str(post.get("conversation_id") or "")
        # Only original top-level posts become records; replies live in reviews[].
        if (
            not post_id
            or post_id != conversation_id
            or not post.get("is_original")
            or post.get("_unavailable")
        ):
            _log.warning(
                "event=twitter_invalid_top_level_post_dropped tweet_id=%s conversation_id=%s",
                post_id or "unknown",
                conversation_id,
            )
            continue

        text = str(post.get("text") or "")
        match_text = " ".join([text, *[str(v) for v in post.get("media_alt_texts", [])]])
        record_id = identifiers.record_id(PLATFORM)
        engagement = post.get("engagement") or {}
        profile = post.get("author_profile") or {}
        handle = post.get("author_handle")
        specs = post.get("specifications") or {}
        price_info = post.get("price") or {}
        language = detect_language(text) if text.strip() else None
        published_at = _utc_iso(post.get("published_at"))
        followers = post.get("author_followers")
        if followers is None:
            followers = profile.get("follower_count")
        author_user_id = post.get("author_user_id") or profile.get("user_id")

        reviews, review_counts = _reviews(post, post_id, window, now_dt)

        media = [
            MediaItem(media_type=item["media_type"], url=item["url"])
            for item in post.get("media") or []
            if item.get("media_type") in {"image", "video", "gif"} and item.get("url")
        ]
        media_types = {item.media_type for item in media}
        content_type = (
            "video" if "video" in media_types
            else "image" if "image" in media_types
            else "gif" if "gif" in media_types
            else "text"
        )

        brand_name = post.get("brand")
        product_name = _matching_product_name(post, request, match_text)
        capacity = Capacity()
        capacity_match = re.match(
            r"\s*(\d+(?:\.\d+)?)\s*([a-z]+)\b", str(specs.get("capacity") or ""), re.I
        )
        if capacity_match:
            capacity = Capacity(
                value=float(capacity_match.group(1)), unit=capacity_match.group(2).lower()
            )
        canonical_id, variant_key = canonical_ids(
            brand_name or request.search.brand,
            product_name,
            capacity.model_dump() if capacity_match else None,
            specs.get("color"),
        )

        price_block = None
        if price_info.get("amount") is not None:
            money = MoneyAmount(amount=price_info.get("amount"), currency=price_info.get("currency"))
            price_block = PriceBlock(
                listed_price=money,
                selling_price=money,
                price_type="mentioned",
                price_observed_at=published_at,
            )

        requested_brand = (request.search.brand or "").casefold()
        is_verified = profile.get("is_verified")
        if is_verified is None:
            is_verified = post.get("author_verified")

        review_summary = {
            "average_rating": None,
            "total_reviews": engagement.get("comments"),
            "total_ratings": None,
            "rating_breakdown": None,
            "aspect_ratings": None,
            "total_photo_count": None,
            "total_video_count": None,
            "recommended_count": None,
            "helpful_vote_count": (
                sum(int(r["helpful_count"] or 0) for r in reviews) if reviews else None
            ),
            "reviews_collected": len(reviews),
            "reviews_outside_date_range": review_counts["outside"],
            "reviews_before_date_filter": review_counts["before_filter"],
            "reviews_in_output": len(reviews),
            "date_window": date_window,
            "top_level_reviews": review_counts["top_level"],
            "replies": len(reviews) - review_counts["top_level"],
            "comments_disabled": post.get("comments_disabled"),
        }

        record = SocialMentionRecord(
            _id=record_id,
            tenant=TenantBlock(tenant_id=_UNASSIGNED, project_id=_UNASSIGNED),
            source=SourceBlock(
                platform=PLATFORM,
                channel="social_media",
                source_type="twitter_post",
                source_item_id=post_id,
                source_url=(
                    f"https://x.com/{handle}/status/{post_id}" if handle else post.get("url")
                ),
                parent_item_id=None,
                published_at=published_at,
                collected_at=now,
                updated_at=None,
                country_code=None,
                marketplace="x.com",
            ),
            content=ContentBlock(
                title=None,
                text=text or None,
                language=language,
                original_language=None,
                content_type=content_type,
                media=media,
                hashtags=re.findall(r"(?<!\w)#\w+", text),
                mentions=re.findall(r"(?<!\w)@\w+", text),
                keywords=list(post.get("matched_product_terms") or []),
            ),
            entities=EntitiesBlock(
                brands=(
                    [BrandEntity(
                        brand_id=None,
                        brand_name=brand_name,
                        brand_role=(
                            "client" if requested_brand and requested_brand == brand_name.casefold()
                            else "mentioned"
                        ),
                    )]
                    if brand_name else []
                ),
                products=(
                    [ProductEntity(
                        product_id=None,
                        product_name=product_name,
                        sku=None,
                        model_number=specs.get("model_number"),
                        product_url=None,
                        canonical_product_id=canonical_id,
                        variant_key=variant_key,
                    )]
                    if product_name else []
                ),
                retailer=RetailerEntity(retailer_id=None, retailer_name=None),
            ),
            taxonomy=TaxonomyBlock(
                industry=options.get("industry") or infer_industry(
                    " ".join(filter(None, [request.search.category, request.search.product]))
                ),
                category="social_media",
                subcategory=None,
                product_type=product_name,
                taxonomy_version=None,
                mapping_method="search_derived",
                mapping_status="mapped" if product_name else "unmapped",
            ),
            product_attributes=ProductAttributesBlock(
                model_number=specs.get("model_number"),
                model_name=specs.get("model_name"),
                capacity=capacity,
                color=specs.get("color"),
                energy_rating=specs.get("energy_rating"),
                highlights=[],
                variants=[],
                manufacturer=None,
                specifications=specs,
                variant_details=[],
            ),
            commercial=CommercialBlock(price=price_block),
            metrics=MetricsBlock(
                rating=None,
                engagement=EngagementMetric(
                    likes=engagement.get("likes"),
                    comments=engagement.get("comments"),
                    shares=engagement.get("reposts"),
                    views=engagement.get("views"),
                    reactions=None,
                ),
                helpful_votes=None,
                review_count=len(reviews),
                author_followers=followers,
                reach=None,
                overall_rating=None,
                total_ratings=None,
                total_reviews=engagement.get("comments"),
                rating_distribution=None,
            ),
            author=AuthorBlock(
                source_author_id_hash=_sha(author_user_id or handle),
                display_name=post.get("author_name"),
                author_type="brand" if profile.get("verified_type") == "Business" else "user",
                is_verified_purchase=None,
                profile_url=f"https://x.com/{handle}" if handle else None,
                follower_count=followers,
                seller_rating=None,
                badge=None,
                location=profile.get("location") or None,
                author_id=author_user_id,
                username=_handle(handle),
                avatar_url=profile.get("profile_image_url"),
                verified=is_verified,
            ),
            campaign=CampaignBlock(),
            deduplication=DeduplicationBlock(
                content_hash="sha256:" + hashlib.sha256(f"{post_id}{text}".encode("utf-8")).hexdigest(),
                duplicate_status="unique",
                canonical_record_id=record_id,
                duplicate_of=None,
            ),
            provenance=ProvenanceBlock(
                collection_run_id=run_id,
                connector_name=CONNECTOR_NAME,
                connector_version=CONNECTOR_VERSION,
                normalizer_version=NORMALIZER_VERSION,
                source_payload_ref=None,
                ingestion_timestamp=now,
            ),
            quality=QualityBlock(),
            lifecycle=LifecycleBlock(first_seen_at=now, last_seen_at=now, record_status="active"),
            review_summary=review_summary,
            reviews=reviews,
        )
        records.append(record)
    return records
