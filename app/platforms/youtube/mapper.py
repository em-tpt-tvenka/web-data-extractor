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
from app.platforms.youtube import parsing, sentiment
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
    RetailerEntity,
    ProvenanceBlock,
    QualityBlock,
    SocialMentionRecord,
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
        retailer=RetailerEntity(),  # no retailer on YouTube: fields stay null
    )
    return entities, l_plat, pid, pname


def _region_code(request: ScrapeJobRequest) -> str | None:
    yt_opts = (request.platform_options or {}).get("youtube") or {}
    return parsing.infer_region_code(request.search.marketplace, yt_opts.get("region_code"))


def _creator_author(video: dict[str, Any]) -> AuthorBlock:
    """The video's creator (channel). All channel details live in ``author``;
    YouTube records carry no separate ``entities.user`` object."""
    channel_id = video.get("channel_id")
    channel_url = video.get("channel_url")
    username = video.get("channel_username") or parsing.extract_username(channel_url)
    display_name = video.get("channel_title")
    uid = channel_id or username or display_name
    return AuthorBlock(
        source_author_id_hash=sha_hash(uid) if uid else None,
        display_name=display_name,
        author_type="creator",
        profile_url=channel_url,
        follower_count=video.get("channel_subscribers"),
        location=video.get("channel_country"),
        author_id=str(uid) if uid else None,
        username=username,
        avatar_url=video.get("channel_avatar"),
        verified=video.get("channel_verified"),
    )


def _embedded_comment(comment: dict[str, Any], lang: str | None) -> dict[str, Any]:
    """One comment embedded in the video record's ``comments`` list — the
    YouTube counterpart of an e-commerce listing's embedded ``reviews``."""
    ch_id = comment.get("author_channel_id")
    ch_url = comment.get("author_channel_url")
    display_name = comment.get("author_name")
    username = parsing.extract_username(ch_url) or (
        display_name if str(display_name or "").startswith("@") else None
    )
    uid = ch_id or username or display_name
    text = clean_text(comment.get("text")) or ""
    out: dict[str, Any] = {
        "comment_id": str(comment.get("comment_id") or ""),
        "parent_comment_id": comment.get("parent_comment_id"),
        "is_reply": bool(comment.get("is_reply")),
        "author_name": display_name,
        "author_username": username,
        "author_channel_id": ch_id,
        "author_channel_url": ch_url,
        "author_avatar_url": comment.get("author_profile_image_url"),
        "author_id_hash": sha_hash(uid) if uid else None,
        "author_is_creator": comment.get("author_is_creator"),
        "author_verified": comment.get("author_verified"),
        "text": text,
        "language": lang,
        "like_count": comment.get("like_count") or 0,
        "reply_count": comment.get("reply_count") or 0,
        "published_at": comment.get("published_at"),
        "published_relative": comment.get("published_relative"),
        "updated_at": comment.get("updated_at"),
        "url": comment.get("url"),
        "hashtags": parsing.extract_hashtags(text),
        "sentiment": sentiment.classify(text),
    }
    return {k: v for k, v in out.items() if v is not None}


def _comment_summary(
    video: dict[str, Any],
    request: ScrapeJobRequest,
    all_comments: list[dict[str, Any]],
    kept: list[dict[str, Any]],
) -> dict[str, Any]:
    replies = sum(1 for c in kept if c.get("is_reply"))
    return {
        "total_comments": video.get("comment_count"),
        "comments_collected": len(kept),
        "top_level_comments": len(kept) - replies,
        "replies": replies,
        "total_comment_likes": sum(int(c.get("like_count") or 0) for c in kept),
        "comments_disabled": bool(video.get("comments_disabled")),
        "comments_before_date_filter": len(all_comments),
        "comments_outside_date_range": len(all_comments) - len(kept),
        "date_window": request.scraping_options.date_range.type.value,
    }


def _date_only(value: str | None) -> str | None:
    return str(value)[:10] if value else None


def _reply_from_comment(r: dict[str, Any]) -> dict[str, Any]:
    """One reply nested under its parent comment's ``replies`` list.
    YouTube shows no repost or view count on a comment, so those are null."""
    return {
        "reply_id": r.get("comment_id"),
        "reply_author_name": r.get("author_name"),
        "reply_author_username": r.get("author_username"),
        "reply_text": r.get("text"),
        "posted_date": _date_only(r.get("published_at")),
        "like_count": r.get("like_count") or 0,
        "comment_count": r.get("reply_count") or 0,
        "repost_count": None,
        "view_count": None,
        "reply_author_channel_id": r.get("author_channel_id"),
        "reply_author_channel_url": r.get("author_channel_url"),
        "reply_author_id_hash": r.get("author_id_hash"),
        "published_at": r.get("published_at"),
        "reply_url": r.get("url"),
        "language": r.get("language"),
        "hashtags": r.get("hashtags") or [],
        "sentiment": r.get("sentiment"),
    }


def _review_from_comment(
    c: dict[str, Any],
    parent_product_id: str | None,
    replies: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """A top-level comment in the e-commerce ``reviews[]`` field layout, with
    its replies nested in ``replies``. Fields a YouTube comment has no
    equivalent for (rating, title, verified purchase, variant, reposts,
    views…) are null; YouTube-only details follow the standard review fields."""
    replies = replies or []
    return {
        # ── standard e-commerce review fields ──
        "reviewer_name": c.get("author_name"),
        "rating": None,
        "title": None,
        "review_text": c.get("text"),
        "verified_purchase": None,
        "posted_date": _date_only(c.get("published_at")),
        "posted_relative": c.get("published_relative"),
        "helpful_count": c.get("like_count") or 0,
        "like_count": c.get("like_count") or 0,
        # Replies YouTube reports for the comment (at least the ones collected).
        "comment_count": max(int(c.get("reply_count") or 0), len(replies)),
        "repost_count": None,
        "view_count": None,
        "review_id": c.get("comment_id"),
        "reviewer_location": None,
        "country_code": None,
        "variant": None,
        "sub_ratings": None,
        "images": [],
        "videos": [],
        "reviewer_id_hash": c.get("author_id_hash"),
        "parent_product_id": parent_product_id,
        "variant_id": None,
        "platform_variant_id": None,
        "variant_name": None,
        "variant_attributes": None,
        "variant_mapping": {"status": None, "method": None, "confidence": None},
        "language": c.get("language"),
        # ── YouTube-only fields ──
        "review_type": "youtube_comment",
        "reviewer_type": "creator" if c.get("author_is_creator") else "commenter",
        "reviewer_username": c.get("author_username"),
        "reviewer_channel_id": c.get("author_channel_id"),
        "reviewer_profile_url": c.get("author_channel_url"),
        "reviewer_avatar_url": c.get("author_avatar_url"),
        "reviewer_verified": c.get("author_verified"),
        "published_at": c.get("published_at"),
        "updated_at": c.get("updated_at"),
        "review_url": c.get("url"),
        "hashtags": c.get("hashtags") or [],
        "sentiment": c.get("sentiment"),
        "replies": [_reply_from_comment(r) for r in replies],
    }


def _nested_reviews(
    comments: list[dict[str, Any]], parent_product_id: str | None
) -> list[dict[str, Any]]:
    """Top-level comments as ``reviews``, each carrying its own replies."""
    replies_by_parent: dict[str, list[dict[str, Any]]] = {}
    for c in comments:
        if c.get("is_reply") and c.get("parent_comment_id"):
            replies_by_parent.setdefault(str(c["parent_comment_id"]), []).append(c)
    return [
        _review_from_comment(c, parent_product_id, replies_by_parent.get(str(c.get("comment_id")), []))
        for c in comments
        if not c.get("is_reply")
    ]


def _review_summary(cs: dict[str, Any]) -> dict[str, Any]:
    """``comment_summary`` in the e-commerce ``review_summary`` field layout."""
    return {
        # ── standard e-commerce review_summary fields ──
        "average_rating": None,
        "total_reviews": cs.get("total_comments"),
        "total_ratings": None,
        "rating_breakdown": None,
        "aspect_ratings": None,
        "total_photo_count": None,
        "total_video_count": None,
        "recommended_count": None,
        "helpful_vote_count": cs.get("total_comment_likes"),
        "reviews_collected": cs.get("comments_collected"),
        "reviews_outside_date_range": cs.get("comments_outside_date_range"),
        "reviews_before_date_filter": cs.get("comments_before_date_filter"),
        "reviews_in_output": cs.get("comments_collected"),
        "date_window": cs.get("date_window"),
        # ── YouTube-only fields ──
        "top_level_reviews": cs.get("top_level_comments"),
        "replies": cs.get("replies"),
        "comments_disabled": cs.get("comments_disabled"),
    }


def _video_record(
    video: dict[str, Any],
    request: ScrapeJobRequest,
    run_id: str,
    *,
    linked_product: dict[str, Any] | None = None,
    comments: list[dict[str, Any]] | None = None,
    comment_summary: dict[str, Any] | None = None,
) -> SocialMentionRecord:
    video_id = str(video.get("video_id") or "")
    title = clean_text(video.get("title"))
    desc = clean_text(video.get("description"))
    body = desc or title or ""
    scraped_at = video.get("scraped_at") or now_iso()
    source_type, channel, content_type = classify_mention(MentionKind.YOUTUBE_VIDEO)
    author = _creator_author(video)
    entities, linked_platform, linked_pid, linked_pname = _entities_for(video, request, linked_product)

    media: list[MediaItem] = []
    if video.get("url"):
        media.append(MediaItem(media_type="video", url=video["url"]))
    if video.get("thumbnail_url"):
        media.append(MediaItem(media_type="image", url=video["thumbnail_url"]))

    tags = video.get("tags") or []
    hashtags = parsing.extract_hashtags(desc, tags)
    rec_id = identifiers.record_id(PLATFORM)
    pub = video.get("published_at")
    comments = comments or []
    secs = parsing.duration_seconds(video.get("duration"))
    transcript = dict(video.get("transcript") or parsing.empty_transcript("not_requested"))
    if transcript.get("available"):
        transcript["sentiment"] = sentiment.classify(transcript.get("text"))

    extras: dict[str, Any] = {
        "video_id": video_id,
        "duration": parsing.format_duration(secs),
        "duration_seconds": secs,
        "comments_disabled": bool(video.get("comments_disabled")),
        "comments_fetched": len(comments),
        "sentiment_summary": {
            **sentiment.summarize(comments),
            "title_sentiment": sentiment.classify(title)["label"],
            "description_sentiment": sentiment.classify(desc)["label"],
            "transcript_sentiment": (transcript.get("sentiment") or {}).get("label"),
        },
        "transcript": transcript,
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
        product_attributes=ProductAttributesBlock(
            model_number=(linked_product or {}).get("model_number"),
        ),
        commercial=CommercialBlock(),
        metrics=MetricsBlock(
            engagement=EngagementMetric(
                views=video.get("view_count"),
                likes=video.get("like_count"),
                comments=video.get("comment_count"),
            ),
            author_followers=video.get("channel_subscribers"),
            review_count=len(comments),
            total_reviews=video.get("comment_count"),
        ),
        author=author,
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
        review_summary=_review_summary(comment_summary or {}),
        reviews=_nested_reviews(comments, linked_pid),
        **extras,
    )


def build_records(
    video: dict[str, Any],
    request: ScrapeJobRequest,
    run_id: str,
    *,
    linked_product: dict[str, Any] | None = None,
) -> list[SocialMentionRecord]:
    """One record per video with the same field set as an e-commerce listing:
    the video's details, its creator (``author``), the comments in ``reviews``
    with a ``review_summary``, plus ``transcript`` and ``sentiment_summary``.
    Fields YouTube has no equivalent for are null."""
    window = resolve_window(request.scraping_options.date_range)
    all_comments = video.get("comments") or []

    def _in_range(c: dict[str, Any]) -> bool:
        return in_window(parse_date(_published_date_str(c.get("published_at"))), window)

    # The date range applies to comments and replies alike. A reply is kept
    # only under a kept parent comment, since it is shown nested inside it.
    kept_top_ids = {
        str(c.get("comment_id")) for c in all_comments if not c.get("is_reply") and _in_range(c)
    }
    kept = [
        c for c in all_comments
        if _in_range(c)
        and (not c.get("is_reply") or str(c.get("parent_comment_id")) in kept_top_ids)
    ]

    langs = detect_languages([c.get("text") for c in kept])
    embedded = [_embedded_comment(c, lang) for c, lang in zip(kept, langs)]
    return [
        _video_record(
            video,
            request,
            run_id,
            linked_product=linked_product,
            comments=embedded,
            comment_summary=_comment_summary(video, request, all_comments, kept),
        )
    ]
