"""Instagram post model -> SocialMentionRecord.

One ``social_mention`` record per post (image, carousel or reel). Comments are
embedded in ``reviews`` (as Flipkart/Amazon embed reviews in a listing) with a
``review_summary``; every optional block follows the request's
``platform_options.instagram`` flags.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from datetime import date, datetime, timezone

from app.core import identifiers
from app.core.logging import get_logger
from app.platforms.categories import RECORD_TYPE_MENTION
from app.platforms.common import canonical_ids, infer_industry, media_items
from app.platforms.instagram import parsing
from app.platforms.instagram.options import ElectronicsCategory, InstagramOptions
from app.schemas.record import (
    AuthorBlock,
    BrandEntity,
    CampaignBlock,
    CommercialBlock,
    ContentBlock,
    DeduplicationBlock,
    EngagementMetric,
    EntitiesBlock,
    LifecycleBlock,
    LocationBlock,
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

PLATFORM = "instagram"
CHANNEL = "social_media"
MARKETPLACE = "instagram.com"
CONNECTOR_NAME = "instagram_connector"
CONNECTOR_VERSION = "1.0.0"
NORMALIZER_VERSION = "1.0.0"
_UNASSIGNED = "__unassigned__"

_log = get_logger("instagram.mapper")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash(*parts: str) -> str:
    return hashlib.sha256("|".join(p or "" for p in parts).encode()).hexdigest()


def options_for(request: ScrapeJobRequest) -> InstagramOptions:
    return InstagramOptions(**(request.options_for_platform() or {}))


def caption_fingerprint(caption: str | None) -> str | None:
    """Normalised caption used to spot reposts (same text, different post)."""
    text = re.sub(r"[#@]\w+|https?://\S+", " ", (caption or "").lower())
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    return _hash(text) if len(text) >= 20 else None


def sentiment_of(text: str | None) -> str | None:
    if not text:
        return None
    # Lazy import: the reporting package is optional for scraping.
    from app.reporting.nlp.sentiment_classifier import classify
    label = classify(None, text)
    if label in (None, "unclassified"):
        # The shared lexicon is English-only; Instagram text is emoji / slang heavy.
        label = parsing.social_sentiment(text) or label
    return label


def content_types_of(model: dict, request: ScrapeJobRequest) -> list[str]:
    return _PostContext(model, request, options_for(request)).content_types()


def post_sentiment(model: dict, request: ScrapeJobRequest) -> str | None:
    return sentiment_of(_PostContext(model, request, options_for(request)).text_for_analysis)


def post_date(model: dict) -> date | None:
    try:
        return datetime.fromisoformat(model["taken_at"]).date() if model.get("taken_at") else None
    except (TypeError, ValueError):
        return None


class _PostContext:
    def __init__(self, model: dict, request: ScrapeJobRequest, opts: InstagramOptions) -> None:
        self.m = model
        self.request = request
        self.opts = opts
        self.caption = model.get("caption") or ""
        self.owner = model.get("owner") or {}
        self.profile = model.get("author_profile") or {}
        self.hashtags = parsing.extract_hashtags(self.caption)
        self.mentions = list(dict.fromkeys(parsing.extract_mentions(self.caption)
                                           + [u.lower() for u in model.get("tagged_users") or []]))
        self.followers = self.profile.get("follower_count")
        if self.followers is None:
            self.followers = self.owner.get("follower_count")
        self.is_verified = bool(self.profile.get("is_verified") or self.owner.get("is_verified"))
        self.sponsored = parsing.is_sponsored(model)
        self.text_for_analysis = " ".join(filter(None, [self.caption, model.get("accessibility_caption")]))
        self.category = self._category()
        username = (self.owner.get("username") or "").lower()
        brand = (request.search.brand or "").lower().replace(" ", "")
        # A business account carrying the searched brand's name = the brand itself.
        self.is_brand = bool(brand and brand in username and (self.profile.get("is_business")
                                                            or self.is_verified))
        self.is_influencer = not self.is_brand and (
            (self.followers or 0) >= opts.influencer_min_followers or self.is_verified)

    def content_types(self) -> list[str]:
        """Which of the request's content types this post belongs to."""
        types: list[str] = []
        if self.sponsored or self.is_brand:
            types.append("advertisements")
        else:
            types.append("public_posts")
        if self.is_influencer:
            types.append("influencer_reviews")
        elif not self.is_brand:
            types.append("customer_feedback")
        if self.m.get("videos") or self.m.get("media_type") == "video" or self.m.get("source_type") == "reel":
            types.append("videos")
        return types

    def _category(self) -> str | None:
        if self.opts.category is not ElectronicsCategory.auto:
            return self.opts.category.value
        return parsing.infer_category(self.caption, self.request.search)

    # ── blocks ──────────────────────────────────────────────────────────

    def product_urls(self) -> list[str]:
        if not self.opts.include_product_urls:
            return []
        urls = [t.get("url") for t in self.m.get("product_tags") or [] if t.get("url")]
        urls += parsing.extract_urls(self.caption)
        urls += self.profile.get("external_urls") or []
        return list(dict.fromkeys(u for u in urls if u))

    def entities(self) -> EntitiesBlock:
        search = self.request.search
        brands = [BrandEntity(brand_name=search.brand, brand_role="mentioned")] if search.brand else []
        products: list[ProductEntity] = []
        urls = self.product_urls()
        if parsing.mentions_requested(self.caption, search):
            name = " ".join(p for p in [search.brand, search.product]
                            if p and not (p == search.brand and search.brand.lower() in search.product.lower()))
            cid, vkey = canonical_ids(search.brand, search.product)
            products.append(ProductEntity(product_name=name or search.product, canonical_product_id=cid,
                                          variant_key=vkey, product_url=urls[0] if urls else None))
        for tag in self.m.get("product_tags") or []:
            products.append(ProductEntity(
                product_id=tag.get("product_id"), product_name=tag.get("name"),
                product_url=tag.get("url") if self.opts.include_product_urls else None,
            ))
        # The post author lives in `author`; Instagram itself is the "retailer"
        # (the splitter files it under RETAILER_INSTAGRAM).
        ents = EntitiesBlock(brands=brands, products=products,
                             retailer=RetailerEntity(retailer_name="Instagram"))
        if urls:
            ents.product_urls = urls  # extra field, list of every product link found
        return ents

    def taxonomy(self) -> TaxonomyBlock:
        has = self.category is not None
        return TaxonomyBlock(
            industry=infer_industry(f"{self.category or ''} {self.request.search.product}"),
            category=self.category,
            product_type=self.request.search.product,
            mapping_method=("request_option" if self.opts.category is not ElectronicsCategory.auto
                            else "keyword_inferred") if has else "unmapped",
            mapping_status="mapped" if has else "unmapped",
        )

    def attributes(self) -> ProductAttributesBlock:
        if not self.opts.include_product_specs:
            return ProductAttributesBlock()
        specs = parsing.extract_specs(self.text_for_analysis)
        return ProductAttributesBlock(model_name=self.request.search.product, specifications=specs)

    def commercial(self) -> CommercialBlock:
        price = None
        for tag in self.m.get("product_tags") or []:
            try:
                amount = float(str(tag.get("price")).replace(",", "")) if tag.get("price") else None
            except ValueError:
                amount = None
            if amount:
                price = {"amount": amount, "currency": tag.get("currency")}
                break
        price = price or parsing.extract_price(self.caption)
        if not price:
            return CommercialBlock()
        return CommercialBlock(price=PriceBlock(
            selling_price=MoneyAmount(amount=price["amount"], currency=price["currency"]),
            price_type="mentioned_in_post", price_observed_at=self.m.get("scraped_at"),
        ))

    def metrics(self) -> MetricsBlock:
        eng = EngagementMetric()
        if self.opts.include_engagement:
            eng = EngagementMetric(likes=self.m.get("like_count"), comments=self.m.get("comment_count"),
                                   shares=self.m.get("share_count"), views=self.m.get("view_count"))
        metrics = MetricsBlock(engagement=eng, author_followers=self.followers,
                               reach=self.m.get("view_count") if self.opts.include_engagement else None)
        # Reposts (Instagram's repost feature), a key of its own under metrics.
        metrics.repost = self.m.get("repost_count") if self.opts.include_engagement else None
        if self.opts.include_engagement and self.followers:
            interactions = (self.m.get("like_count") or 0) + (self.m.get("comment_count") or 0)
            metrics.engagement_rate = round(interactions / self.followers * 100, 3)
        return metrics

    def author(self) -> AuthorBlock:
        username = self.owner.get("username")
        author = AuthorBlock(
            source_author_id_hash=_hash(self.owner.get("id") or username) if (self.owner.get("id") or username) else None,
            display_name=self.owner.get("full_name") or username,
            profile_url=f"{parsing.BASE_URL}/{username}/" if username else None,
            follower_count=self.followers,
            badge="verified" if self.is_verified else None,
        )
        author.username = username
        if self.opts.detect_influencer:
            author.author_type = "brand" if self.is_brand else ("influencer" if self.is_influencer else "user")
            author.influencer_tier = parsing.influencer_tier(self.followers)
            author.is_influencer = self.is_influencer
            author.account_category = self.profile.get("category")
            author.is_business_account = self.profile.get("is_business")
            author.following_count = self.profile.get("following_count")
            author.media_count = self.profile.get("media_count")
        else:
            author.author_type = "user"
        return author

    def media(self) -> list:
        images = self.m.get("images") if self.opts.include_images else []
        videos = self.m.get("videos") if self.opts.include_videos else []
        return media_items(images, videos)

    def transcripts(self) -> list[dict] | None:
        """One entry per video of the post (ElevenLabs speech-to-text), or None
        when the post was not transcribed. The video's URL is only repeated
        here when include_videos allows video URLs in the output."""
        raw = self.m.get("transcripts")
        if raw is None or not self.opts.transcribe_videos:
            return None
        videos = self.m.get("videos") or []
        out: list[dict] = []
        for t in raw:
            item = {
                "video_index": t.get("video_index"),
                "media_url": (videos[t["video_index"]]
                              if self.opts.include_videos and isinstance(t.get("video_index"), int)
                              and t["video_index"] < len(videos) else None),
                "provider": "elevenlabs",
                "status": t.get("status"),
                "text": t.get("text"),
                "language_code": t.get("language_code"),
                "language_probability": t.get("language_probability"),
                "duration_seconds": t.get("duration_seconds"),
                "error": t.get("error"),
            }
            if self.opts.perform_sentiment_analysis and t.get("text"):
                item["sentiment"] = sentiment_of(t["text"])
            out.append(item)
        return out

    def comments(self) -> tuple[list[dict], dict | None]:
        if not self.opts.include_comments:
            return [], None
        out: list[dict] = []
        counts: Counter = Counter()
        owner = (self.owner.get("username") or "").lower()
        caption_head = self.caption.strip()[:80]
        caption_pk = self.m.get("caption_pk")
        posted_at = self.m.get("taken_at")
        for c in self.m.get("comments") or []:
            text = c.get("text")
            if not text:
                continue
            # Instagram can return the caption as the first "comment" by the
            # owner. Drop it by its id; without one, only an owner comment
            # with the caption's text and the post's own time (when both are
            # known): a later owner comment repeating the caption is kept (M1).
            if caption_pk:
                if c.get("comment_id") == caption_pk:
                    continue
            elif caption_head and (c.get("username") or "").lower() == owner \
                    and text.strip()[:80] == caption_head \
                    and (not c.get("created_at") or not posted_at or c.get("created_at") == posted_at):
                continue
            item = {
                "review_id": c.get("comment_id"),
                "review_type": "comment",
                "review_text": text,
                "language": parsing.detect_post_language(text, self.request.search.language),
                "reviewer_name": c.get("username"),
                "reviewer_verified": c.get("user_is_verified"),
                "posted_at": c.get("created_at"),
                "posted_date": (c.get("created_at") or "")[:10] or None,
                "like_count": c.get("like_count"),
                "reply_count": c.get("reply_count"),
                "parent_comment_id": c.get("parent_comment_id"),
                "hashtags": parsing.extract_hashtags(text),
                "mentions": parsing.extract_mentions(text),
            }
            if self.opts.perform_sentiment_analysis:
                item["sentiment"] = sentiment_of(text)
                counts[item["sentiment"]] += 1
            out.append(item)
        extracted = len(out)
        replies = sum(1 for c in out if c.get("parent_comment_id"))
        nested = _nest_replies(out)
        available = self.m.get("comment_count")
        summary = {
            "comments_available": available,
            "comments_extracted": extracted,
            "top_level_extracted": extracted - replies,
            "replies_extracted": replies,
            "coverage_percent": round(extracted / available * 100, 1) if available else None,
            "collection_method": self.m.get("comments_source"),
        }
        failures = self.m.get("comment_fetch_failures") or 0
        if failures:
            # Requests Instagram kept refusing after every retry: the missing
            # comments exist but were not collected.
            summary["comment_requests_failed"] = failures
        truncated = self.m.get("comments_truncated")
        if truncated:
            # Stopped by instagram_max_comment_fetch_seconds: more were available.
            summary["comments_truncated"] = truncated
        if available and extracted < available and self.m.get("comments_source") == "api" \
                and self.opts.max_comments_per_post is None and not failures and not truncated:
            # Everything the API pages through was taken; the rest of Instagram's
            # count is comments it does not serve (filtered/hidden/restricted/deleted).
            summary["not_served_by_instagram"] = available - extracted
        if self.opts.perform_sentiment_analysis:
            summary["sentiment_distribution"] = dict(counts)
        return nested, summary


def _nest_replies(items: list[dict]) -> list[dict]:
    """Top-level comments, each with its replies under ``replies`` (oldest
    first; [] when it has none). A reply whose parent comment was not
    collected stays top-level, keeping its ``parent_comment_id`` so it is
    not lost."""
    top_by_id: dict[str, dict] = {}
    for item in items:
        if not item.get("parent_comment_id"):
            item["replies"] = []
            if item.get("review_id"):
                top_by_id[item["review_id"]] = item
    out: list[dict] = []
    for item in items:
        parent = top_by_id.get(item.get("parent_comment_id") or "")
        if parent is not None:
            item["review_type"] = "reply"
            parent["replies"].append(item)
        else:
            out.append(item)
    for parent in top_by_id.values():
        parent["replies"].sort(key=lambda r: r.get("posted_at") or "")
    return out


def build_records(model: dict, request: ScrapeJobRequest, run_id: str) -> list[SocialMentionRecord]:
    try:
        return [_post_record(model, request, run_id)]
    except Exception as exc:
        _log.warning("event=post_map_failed shortcode=%s error=%s", model.get("shortcode"), exc)
        return []


def _post_record(model: dict, request: ScrapeJobRequest, run_id: str) -> SocialMentionRecord:
    opts = options_for(request)
    ctx = _PostContext(model, request, opts)
    scraped_at = model.get("scraped_at") or _now_iso()
    caption = ctx.caption or None
    # Noise-aware detection (codes/prices/hashtags removed), request language as fallback.
    language = parsing.detect_post_language(caption, request.search.language)
    record_id = identifiers.record_id(PLATFORM)
    fingerprint = caption_fingerprint(caption)
    content_hash = identifiers.content_hash(PLATFORM, fingerprint or model.get("shortcode") or "")
    reviews, review_summary = ctx.comments()

    content = ContentBlock(
        title=(caption or "")[:120] or None, text=caption, language=language, original_language=language,
        content_type=model.get("source_type") or "post", media=ctx.media(),
        hashtags=ctx.hashtags, mentions=ctx.mentions,
        keywords=[k for k in request.search.keywords if k and k.lower() in (caption or "").lower()],
    )
    if opts.perform_sentiment_analysis:
        content.sentiment = sentiment_of(ctx.text_for_analysis)
    transcripts = ctx.transcripts()
    if transcripts is not None:
        content.transcripts = transcripts
        content.transcript = " ".join(t["text"] for t in transcripts if t.get("text")) or None
    content.is_sponsored = ctx.sponsored
    content.content_types = ctx.content_types()
    if ctx.sponsored:
        content.sponsor_usernames = model.get("sponsor_usernames") or []

    loc = model.get("location") or {}
    record = SocialMentionRecord(
        _id=record_id,
        record_type=RECORD_TYPE_MENTION,
        tenant=TenantBlock(tenant_id=_UNASSIGNED, project_id=_UNASSIGNED),
        source=SourceBlock(
            platform=PLATFORM, channel=CHANNEL, source_type=model.get("source_type") or "post",
            source_item_id=model.get("shortcode"), source_url=model.get("url"),
            parent_item_id=None, published_at=model.get("taken_at"), collected_at=scraped_at,
            marketplace=MARKETPLACE, country_code=opts.country,
        ),
        content=content,
        entities=ctx.entities(),
        taxonomy=ctx.taxonomy(),
        product_attributes=ctx.attributes(),
        commercial=ctx.commercial(),
        metrics=ctx.metrics(),
        author=ctx.author(),
        location=LocationBlock(city=loc.get("city"), region=loc.get("name"),
                               location_precision="place") if loc.get("name") else None,
        campaign=CampaignBlock(),
        deduplication=DeduplicationBlock(content_hash=content_hash, canonical_record_id=record_id),
        provenance=ProvenanceBlock(
            collection_run_id=run_id, connector_name=CONNECTOR_NAME, connector_version=CONNECTOR_VERSION,
            normalizer_version=NORMALIZER_VERSION, ingestion_timestamp=_now_iso(),
            source_payload_ref=model.get("source_query"),
        ),
        quality=QualityBlock(),
        lifecycle=LifecycleBlock(first_seen_at=scraped_at, last_seen_at=scraped_at),
        review_summary=review_summary,
        reviews=reviews,
    )
    record.source.post_id = model.get("post_id")
    record.source.media_type = model.get("media_type")
    return record
