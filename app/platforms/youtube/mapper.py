from __future__ import annotations

from typing import Any

from app.core import identifiers
from app.core.periods import in_window, resolve_window
from app.platforms.categories import RECORD_TYPE_MENTION, MentionKind, classify_mention
from app.platforms.common import (
    canonical_ids,
    clean_text,
    empty_campaign,
    infer_industry,
    now_iso,
    parse_date,
    placeholder_tenant,
    sha_hash,
)
from app.platforms.youtube import parsing
from app.processing.language import detect_language, detect_languages
from app.schemas.record import (
    AuthorBlock,
    BrandEntity,
    CommercialBlock,
    ContentBlock,
    DeduplicationBlock,
    EngagementMetric,
    EntitiesBlock,
    LifecycleBlock,
    MediaItem,
    MetricsBlock,
    ProductAttributesBlock,
    ProductEntity,
    ProvenanceBlock,
    QualityBlock,
    SocialMentionRecord,
    SocialUserEntity,
    SourceBlock,
    TaxonomyBlock,
)
from app.schemas.scraping import ScrapeJobRequest

PLATFORM = "youtube"
CONNECTOR_NAME = "youtube_connector"
CONNECTOR_VERSION = "1.0.0"
NORMALIZER_VERSION = "1.0.0"


def _published_date_str(iso_ts: str | None) -> str | None:
    if not iso_ts:
        return None
    return str(iso_ts)[:10]


def _entities_for(
    video: dict[str, Any],
    request: ScrapeJobRequest,
    linked_product: dict[str, Any] | None,
    *,
    user: SocialUserEntity | None = None,
) -> tuple[EntitiesBlock, str | None, str | None, str | None]:
    if linked_product:
        pid = linked_product.get("product_id")
        pname = linked_product.get("product_name")
        brand = linked_product.get("brand") or request.search.brand
        purl = linked_product.get("product_url")
        sku = linked_product.get("sku")
        model_no = linked_product.get("model_number")
        canon_id = linked_product.get("canonical_product_id")
        variant_key = linked_product.get("variant_key")
        if not canon_id and (brand or pname):
            canon_id, variant_key = canonical_ids(brand, pname, None, None)
        l_plat = linked_product.get("platform") or request.platform.value
    else:
        pid = None
        pname = request.search.product
        brand = request.search.brand
        purl = None
        sku = None
        model_no = None
        canon_id, variant_key = canonical_ids(brand, pname, None, None)
        l_plat = None

    brands = [BrandEntity(brand_name=brand, brand_role="client")] if brand else []
    products = (
        [
            ProductEntity(
                product_id=pid,
                product_name=pname,
                sku=sku,
                model_number=model_no,
                product_url=purl,
                canonical_product_id=canon_id,
                variant_key=variant_key,
            )
        ]
        if (pid or pname)
        else []
    )
    entities = EntitiesBlock(
        brands=brands,
        products=products,
        retailer=None,
        user=user,
    )
    return entities, l_plat, pid, pname


def _region_code(request: ScrapeJobRequest) -> str | None:
    yt_opts = (request.platform_options or {}).get("youtube") or {}
    return parsing.infer_region_code(request.search.marketplace, yt_opts.get("region_code"))


def _creator_user(video: dict[str, Any]) -> SocialUserEntity | None:
    channel_id = video.get("channel_id")
    channel_url = video.get("channel_url")
    username = video.get("channel_username") or parsing.extract_username(channel_url)
    display_name = video.get("channel_title")
    uid = channel_id or username or display_name
    if not uid:
        return None
    return SocialUserEntity(
        user_id=str(uid),
        username=username,
        display_name=display_name,
        user_type="creator",
        profile_url=channel_url,
        avatar_url=video.get("channel_avatar"),
        follower_count=video.get("channel_subscribers"),
        verified=video.get("channel_verified"),
        location=video.get("channel_country"),
        source_author_id_hash=sha_hash(uid),
    )


def _comment_user(comment: dict[str, Any]) -> SocialUserEntity | None:
    ch_id = comment.get("author_channel_id")
    ch_url = comment.get("author_channel_url")
    display_name = comment.get("author_name")
    username = parsing.extract_username(ch_url) or (
        display_name if str(display_name or "").startswith("@") else None
    )
    uid = ch_id or username or display_name
    if not uid:
        return None
    return SocialUserEntity(
        user_id=str(uid),
        username=username,
        display_name=display_name,
        user_type="commenter",
        profile_url=ch_url,
        avatar_url=comment.get("author_profile_image_url"),
        source_author_id_hash=sha_hash(uid),
    )


def _video_record(
    video: dict[str, Any],
    request: ScrapeJobRequest,
    run_id: str,
    *,
    linked_product: dict[str, Any] | None = None,
) -> SocialMentionRecord:
    video_id = str(video.get("video_id") or "")
    title = clean_text(video.get("title"))
    desc = clean_text(video.get("description"))
    body = desc or title or ""
    scraped_at = video.get("scraped_at") or now_iso()
    source_type, channel, content_type = classify_mention(MentionKind.YOUTUBE_VIDEO)
    user = _creator_user(video)
    entities, linked_platform, linked_pid, linked_pname = _entities_for(
        video, request, linked_product, user=user
    )

    media: list[MediaItem] = []
    if video.get("url"):
        media.append(MediaItem(media_type="video", url=video["url"]))
    if video.get("thumbnail_url"):
        media.append(MediaItem(media_type="image", url=video["thumbnail_url"]))

    tags = video.get("tags") or []
    hashtags = parsing.extract_hashtags(desc, tags)
    rec_id = identifiers.record_id(PLATFORM)
    pub = video.get("published_at")
    comments = video.get("comments") or []

    extras: dict[str, Any] = {
        "video_id": video_id,
        "duration": video.get("duration"),
        "comments_disabled": bool(video.get("comments_disabled")),
        "comments_fetched": len(comments),
    }
    if video.get("channel_id"):
        extras["channel_id"] = video["channel_id"]
    if linked_platform:
        extras["linked_platform"] = linked_platform
    if linked_pid:
        extras["linked_product_id"] = linked_pid
    if linked_pname:
        extras["linked_product_name"] = linked_pname

    return SocialMentionRecord(
        _id=rec_id,
        record_type=RECORD_TYPE_MENTION,
        tenant=placeholder_tenant(),
        source=SourceBlock(
            platform=PLATFORM,
            channel=channel,
            source_type=source_type,
            source_item_id=video_id,
            source_url=video.get("url"),
            parent_item_id=linked_pid,
            published_at=pub,
            collected_at=scraped_at,
            country_code=_region_code(request),
            marketplace="youtube.com",
        ),
        content=ContentBlock(
            title=title,
            text=body,
            language=video.get("default_language") or detect_language(body),
            content_type=content_type,
            media=media,
            hashtags=hashtags,
            keywords=tags[:20],
        ),
        entities=entities,
        taxonomy=TaxonomyBlock(
            industry=infer_industry(linked_pname or title or ""),
            category="social_video",
            product_type=linked_pname or request.search.product,
            mapping_method="search_derived",
            mapping_status="mapped",
        ),
        product_attributes=ProductAttributesBlock(),
        commercial=CommercialBlock(),
        metrics=MetricsBlock(
            engagement=EngagementMetric(
                views=video.get("view_count"),
                likes=video.get("like_count"),
                comments=video.get("comment_count"),
            ),
            author_followers=video.get("channel_subscribers"),
            review_count=len(comments),
        ),
        author=AuthorBlock(
            source_author_id_hash=user.source_author_id_hash if user else None,
            display_name=video.get("channel_title"),
            author_type="creator",
            profile_url=video.get("channel_url"),
            follower_count=video.get("channel_subscribers"),
        ),
        location=None,
        campaign=empty_campaign(),
        deduplication=DeduplicationBlock(
            content_hash=identifiers.content_hash(PLATFORM, "video", video_id),
            canonical_record_id=rec_id,
        ),
        provenance=ProvenanceBlock(
            collection_run_id=run_id,
            connector_name=CONNECTOR_NAME,
            connector_version=CONNECTOR_VERSION,
            normalizer_version=NORMALIZER_VERSION,
            ingestion_timestamp=now_iso(),
        ),
        quality=QualityBlock(),
        lifecycle=LifecycleBlock(first_seen_at=scraped_at, last_seen_at=scraped_at),
        **extras,
    )


def _comment_record(
    comment: dict[str, Any],
    video: dict[str, Any],
    request: ScrapeJobRequest,
    run_id: str,
    lang: str | None,
    *,
    linked_product: dict[str, Any] | None = None,
) -> SocialMentionRecord:
    video_id = str(video.get("video_id") or "")
    cid = str(comment.get("comment_id") or "")
    text = clean_text(comment.get("text")) or ""
    scraped_at = video.get("scraped_at") or now_iso()
    source_type, channel, content_type = classify_mention(MentionKind.YOUTUBE_COMMENT)
    user = _comment_user(comment)
    entities, linked_platform, linked_pid, linked_pname = _entities_for(
        video, request, linked_product, user=user
    )

    rec_id = identifiers.record_id(PLATFORM)

    extras: dict[str, Any] = {
        "video_id": video_id,
        "video_title": clean_text(video.get("title")),
        "video_url": video.get("url"),
        "is_reply": bool(comment.get("is_reply")),
    }
    if comment.get("parent_comment_id"):
        extras["parent_comment_id"] = comment["parent_comment_id"]
    if comment.get("author_channel_id"):
        extras["author_channel_id"] = comment["author_channel_id"]
    if linked_platform:
        extras["linked_platform"] = linked_platform
    if linked_pid:
        extras["linked_product_id"] = linked_pid
    if linked_pname:
        extras["linked_product_name"] = linked_pname

    return SocialMentionRecord(
        _id=rec_id,
        record_type=RECORD_TYPE_MENTION,
        tenant=placeholder_tenant(),
        source=SourceBlock(
            platform=PLATFORM,
            channel=channel,
            source_type=source_type,
            source_item_id=cid,
            source_url=comment.get("url") or video.get("url"),
            parent_item_id=video_id,
            published_at=comment.get("published_at"),
            collected_at=scraped_at,
            updated_at=comment.get("updated_at"),
            country_code=_region_code(request),
            marketplace="youtube.com",
        ),
        content=ContentBlock(
            title=clean_text(video.get("title")),
            text=text,
            language=lang,
            content_type=content_type,
            hashtags=parsing.extract_hashtags(text),
        ),
        entities=entities,
        taxonomy=TaxonomyBlock(
            industry=infer_industry(linked_pname or video.get("title") or ""),
            category="social_comment",
            product_type=linked_pname or request.search.product,
            mapping_method="search_derived",
            mapping_status="mapped",
        ),
        product_attributes=ProductAttributesBlock(),
        commercial=CommercialBlock(),
        metrics=MetricsBlock(
            engagement=EngagementMetric(
                likes=comment.get("like_count") or 0,
                comments=comment.get("reply_count") or 0,
            ),
        ),
        author=AuthorBlock(
            source_author_id_hash=user.source_author_id_hash if user else None,
            display_name=comment.get("author_name"),
            author_type="commenter",
            profile_url=comment.get("author_channel_url"),
        ),
        location=None,
        campaign=empty_campaign(),
        deduplication=DeduplicationBlock(
            content_hash=identifiers.content_hash(PLATFORM, "comment", video_id, cid),
            canonical_record_id=rec_id,
        ),
        provenance=ProvenanceBlock(
            collection_run_id=run_id,
            connector_name=CONNECTOR_NAME,
            connector_version=CONNECTOR_VERSION,
            normalizer_version=NORMALIZER_VERSION,
            ingestion_timestamp=now_iso(),
        ),
        quality=QualityBlock(),
        lifecycle=LifecycleBlock(first_seen_at=scraped_at, last_seen_at=scraped_at),
        **extras,
    )


def build_records(
    video: dict[str, Any],
    request: ScrapeJobRequest,
    run_id: str,
    *,
    linked_product: dict[str, Any] | None = None,
) -> list[SocialMentionRecord]:
    window = resolve_window(request.scraping_options.date_range)
    records: list[SocialMentionRecord] = [_video_record(video, request, run_id, linked_product=linked_product)]

    kept_comments: list[dict[str, Any]] = []
    for c in video.get("comments") or []:
        pub_date = parse_date(_published_date_str(c.get("published_at")))
        if not in_window(pub_date, window):
            continue
        kept_comments.append(c)

    langs = detect_languages([c.get("text") for c in kept_comments])
    for comment, lang in zip(kept_comments, langs):
        records.append(
            _comment_record(
                comment,
                video,
                request,
                run_id,
                lang,
                linked_product=linked_product,
            )
        )
    return records
