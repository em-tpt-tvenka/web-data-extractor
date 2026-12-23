

from __future__ import annotations

import hashlib
from typing import Any

from app.platforms.categories import RECORD_TYPE_LISTING, is_social_platform
from app.schemas.record import SocialMentionRecord

# Placeholder ids some mappers emit when the page had no product id. They are
# not unique, so a content-derived id is used instead (see _product_id).
_PLACEHOLDER_IDS = {"", "product", "none", "null"}

# Embedded-review keys that are mapped to normalized review fields; every other
# key is preserved verbatim under ``platform_attributes``.
_EMBEDDED_REVIEW_KEYS = {
    "review_id", "reviewer_name", "rating", "title", "review_text", "verified_purchase",
    "posted_date", "posted_relative", "helpful_count", "images", "videos", "language",
    "reviewer_id_hash", "reviewer_location", "country_code", "review_type", "reviewer_type",
}


def _hash(*parts: Any) -> str:
    return hashlib.sha256("|".join("" if p is None else str(p) for p in parts).encode()).hexdigest()


def _first(*values):
    return next((v for v in values if v not in (None, "", [], {})), None)


def _amount(money: dict | None):
    return (money or {}).get("amount")


def doc_id(*parts: str) -> str:
    """Readable, platform-scoped document id, e.g. ``amazon:B0ABC12345``."""
    return ":".join(str(p) for p in parts)


def _product_entity(d: dict) -> dict:
    products = (d.get("entities") or {}).get("products") or []
    return products[0] if products and isinstance(products[0], dict) else {}


def _product_id(d: dict) -> str:
    """The platform's own product id; for listings that is the source item id,
    for reviews the parent item id. Placeholders get a stable content-derived id."""
    src = d.get("source") or {}
    pe = _product_entity(d)
    is_listing = d.get("record_type") == RECORD_TYPE_LISTING
    pid = _first(pe.get("product_id"),
                 src.get("source_item_id") if is_listing else src.get("parent_item_id"))
    if pid is None or str(pid).strip().lower() in _PLACEHOLDER_IDS:
        basis = _first(pe.get("product_url"), src.get("source_url") if is_listing else None,
                       pe.get("product_name"))
        pid = "gen:" + _hash(basis)[:32]
    return str(pid)


def _retailer_id(d: dict) -> str:
    """The retailer's own id as given by the website; falls back to a
    platform-level id (e.g. ``RETAILER_AMAZON``) when the site exposes none."""
    src = d.get("source") or {}
    ent = (d.get("entities") or {}).get("retailer") or {}
    return _first(ent.get("retailer_id"), f"RETAILER_{str(src.get('platform')).upper()}")


def _media(content: dict, kind: str) -> list[str]:
    media = content.get("media") or []
    if not isinstance(media, list):
        return []
    return [m.get("url") for m in media
            if isinstance(m, dict) and m.get("media_type") == kind and m.get("url")]


def _common(d: dict, product_id: str) -> dict:
    src, tenant, prov = d.get("source") or {}, d.get("tenant") or {}, d.get("provenance") or {}
    return {
        "platform": src.get("platform"),
        "product_id": product_id,
        "tenant_id": tenant.get("tenant_id"),
        "project_id": tenant.get("project_id"),
        "marketplace": src.get("marketplace"),
        "last_collection_run_id": prov.get("collection_run_id"),
        "last_scraped_at": src.get("collected_at"),
    }


# ── commercial (price / availability / delivery) — lives on the product ──────

def _commercial_fields(d: dict) -> dict:
    """Price, availability, shipping and offer data for the product. These are
    per-product commercial details, so they are stored on the product document
    (not on the retailer, which only holds retailer identity)."""
    com = d.get("commercial") or {}
    price, avail, deliv = com.get("price") or {}, com.get("availability") or {}, com.get("delivery") or {}
    selling = price.get("selling_price") or {}
    return {
        "current_price": _amount(selling),
        "original_price": _amount(price.get("original_price")),
        "listed_price": _amount(price.get("listed_price")),
        "lowest_price_with_offers": _amount(price.get("lowest_price_with_offers")),
        "discount_amount": price.get("discount_amount"),
        "discount_percentage": price.get("discount_percentage"),
        "currency": _first(selling.get("currency"), (price.get("original_price") or {}).get("currency"),
                           (com.get("price_range") or {}).get("currency")),
        "price_type": price.get("price_type"),
        "price_observed_at": price.get("price_observed_at"),
        "availability_status": avail.get("status"),
        "stock_quantity": avail.get("stock_quantity"),
        "in_stock": {"in_stock": True, "limited_stock": True, "out_of_stock": False}.get(avail.get("status")),
        "shipping": {
            "delivery_charge": _amount(deliv.get("delivery_charge")),
            "delivery_currency": (deliv.get("delivery_charge") or {}).get("currency"),
            "estimated_delivery_date": deliv.get("estimated_delivery_date"),
            "delivery_type": deliv.get("delivery_type"),
        },
        "promotion": com.get("promotion"),
        "payment_options": com.get("payment_options"),
        "warranty": com.get("warranty"),
        "offers_detail": com.get("offers_detail"),
        "price_range": com.get("price_range"),
        "commercial": com or None,  # full block, platform-specific extras included
    }


# ── products ────────────────────────────────────────────────────────────────

def _product_doc(d: dict, product_id: str) -> dict:
    src, content = d.get("source") or {}, d.get("content") or {}
    pe, attrs = _product_entity(d), d.get("product_attributes") or {}
    tax, metrics = d.get("taxonomy") or {}, d.get("metrics") or {}
    is_listing = d.get("record_type") == RECORD_TYPE_LISTING
    brands = [b.get("brand_name") for b in (d.get("entities") or {}).get("brands") or [] if b.get("brand_name")]
    rating = metrics.get("rating") or {}
    return {
        "_id": doc_id(src.get("platform"), product_id),
        **_common(d, product_id),
        # Which retailer sells this product (maps to the retailers collection).
        "retailer_id": _retailer_id(d),
        "title": _first(pe.get("product_name"), content.get("title") if is_listing else None),
        "brand": brands[0] if brands else None,
        "brands": brands,
        "sku": pe.get("sku"),
        "model_number": _first(attrs.get("model_number"), pe.get("model_number")),
        "product_url": _first(pe.get("product_url"), src.get("source_url") if is_listing else None),
        # Cross-platform SKU-grouping keys -- previously computed by platform
        # mappers onto entities.products[0] but never copied onto the
        # flattened product document, so reporting.pricing_analytics (the
        # only current reader) always saw them unset. canonical_product_id
        # groups the same model line across platforms; variant_key pins the
        # exact storage/color configuration within that group.
        "canonical_product_id": pe.get("canonical_product_id"),
        "variant_key": pe.get("variant_key"),
        "country_code": src.get("country_code"),
        # Product-level text and media only exist on listing records; review
        # records carry the review's own text and media instead.
        "description": content.get("text") if is_listing else None,
        "keywords": content.get("keywords") if is_listing else [],
        "images": _media(content, "image") if is_listing else [],
        "videos": _media(content, "video") if is_listing else [],
        "industry": tax.get("industry"),
        "category": tax.get("category"),
        "subcategory": tax.get("subcategory"),
        "product_type": tax.get("product_type"),
        "taxonomy": tax or None,
        "color": attrs.get("color"),
        "capacity": attrs.get("capacity"),
        "energy_rating": attrs.get("energy_rating"),
        "highlights": attrs.get("highlights") or [],
        "variants": attrs.get("variants") or [],
        "manufacturer": attrs.get("manufacturer"),
        "specifications": attrs.get("specifications") or {},
        "product_attributes": attrs or None,
        # Aggregate ratings are product-level and only present on listings.
        "overall_rating": _first(metrics.get("overall_rating"), rating.get("value")) if is_listing else None,
        "total_ratings": metrics.get("total_ratings") if is_listing else None,
        "total_reviews": _first(metrics.get("total_reviews"), metrics.get("review_count")) if is_listing else None,
        "rating_distribution": (metrics.get("rating_distribution") or None) if is_listing else None,
        "review_summary": d.get("review_summary"),
        **_commercial_fields(d),
        "source_record_ids": [d.get("_id")],
    }


def _merge(base: dict, extra: dict) -> dict:
    """Fill empty fields of ``base`` from ``extra`` (never overwrite data)."""
    for k, v in extra.items():
        if k in ("source_record_ids", "linked_product_ids"):
            base[k] = list(dict.fromkeys((base.get(k) or []) + (v or [])))
        elif base.get(k) in (None, "", [], {}) and v not in (None, "", [], {}):
            base[k] = v
    return base


# ── retailers ───────────────────────────────────────────────────────────────

def _retailer_doc(d: dict) -> dict:
    """Retailer identity only — one row per ``(platform, retailer_id)``, shared
    across every product that retailer sells. No product-level data lives here;
    products reference this row via their ``retailer_id`` field, and all pricing
    / availability is stored on the product."""
    src = d.get("source") or {}
    ent = (d.get("entities") or {}).get("retailer") or {}
    tenant, prov = d.get("tenant") or {}, d.get("provenance") or {}
    platform = src.get("platform")
    retailer_id = _retailer_id(d)
    extras = {k: v for k, v in ent.items() if k not in ("retailer_id", "retailer_name")}
    return {
        "_id": doc_id(platform, retailer_id),
        "platform": platform,
        "retailer_id": retailer_id,
        "retailer_name": ent.get("retailer_name"),
        "seller": extras or None,  # e.g. Amazon seller / ships-from, kept as given
        "marketplace": src.get("marketplace"),
        "tenant_id": tenant.get("tenant_id"),
        "project_id": tenant.get("project_id"),
        "last_collection_run_id": prov.get("collection_run_id"),
        "last_scraped_at": src.get("collected_at"),
        "source_record_ids": [d.get("_id")],
    }


# ── reviews ─────────────────────────────────────────────────────────────────

def _review_doc_from_record(d: dict, product_id: str) -> dict:
    """A review that is its own record (Alibaba, Walmart, Best Buy). Samsung
    is not one of these: its mapper always embeds reviews in the listing
    record, so they go through ``_review_doc_from_embedded``."""
    src, content, author = d.get("source") or {}, d.get("content") or {}, d.get("author") or {}
    metrics, loc = d.get("metrics") or {}, d.get("location") or {}
    review_id = str(src.get("source_item_id"))
    review_type = src.get("source_type") or "review"
    known = {"_id", "schema_version", "record_type", "tenant", "source", "content", "entities", "taxonomy",
             "product_attributes", "commercial", "metrics", "author", "location", "campaign",
             "deduplication", "provenance", "quality", "lifecycle", "review_summary", "reviews"}
    return {
        # review_type is part of the identity so product / store / other review
        # types for the same product+review_id can never collide on upsert.
        "_id": doc_id(src.get("platform"), product_id, review_type, review_id),
        **_common(d, product_id),
        "review_id": review_id,
        "review_type": review_type,
        "product_name": _product_entity(d).get("product_name"),
        "product_url": _first(_product_entity(d).get("product_url"), src.get("source_url")),
        "reviewer_name": author.get("display_name"),
        "reviewer_id_hash": author.get("source_author_id_hash"),
        "reviewer_type": author.get("author_type"),
        "reviewer_location": _first(author.get("location"), loc.get("city"), loc.get("region")),
        "country_code": _first(loc.get("country_code"), src.get("country_code")),
        "title": content.get("title"),
        "review_text": content.get("text"),
        "language": content.get("language"),
        "rating": (metrics.get("rating") or {}).get("value"),
        "review_date": src.get("published_at"),
        "review_date_text": None,
        "verified_purchase": author.get("is_verified_purchase"),
        "helpful_votes": metrics.get("helpful_votes"),
        "images": _media(content, "image"),
        "videos": _media(content, "video"),
        "content_hash": (d.get("deduplication") or {}).get("content_hash"),
        # This review is its own record, so it carries a real per-record
        # duplicate_status from the dedup pass.
        "duplicate_status": (d.get("deduplication") or {}).get("duplicate_status"),
        "source_record_id": d.get("_id"),
        "platform_attributes": {k: v for k, v in d.items() if k not in known} or None,
    }


def _review_doc_from_embedded(d: dict, product_id: str, r: dict) -> dict:
    """A review embedded in a listing's ``reviews`` list (Flipkart, Amazon,
    Samsung, Alibaba). ``review_type`` / ``reviewer_type`` default to a customer review;
    Alibaba sets them to tell supplier (store) feedback apart."""
    src, platform = d.get("source") or {}, (d.get("source") or {}).get("platform")
    # More entropy than just (reviewer, date, rating, title, text) to shrink
    # the collision surface for platforms with no native review id: both date
    # fields (not just whichever is present), plus other per-review signals
    # that two genuinely distinct reviews are unlikely to share identically.
    # Deliberately excludes any positional/list-index component -- unlike a
    # cache key, this id must stay stable across re-scrapes of the same
    # product so repeats upsert instead of accumulating duplicates.
    review_id = r.get("review_id") or "gen:" + _hash(
        platform, product_id, r.get("reviewer_name"), r.get("posted_date"), r.get("posted_relative"),
        r.get("rating"), r.get("title"), r.get("review_text"),
        r.get("helpful_count"), r.get("verified_purchase"), r.get("country_code"))
    review_type = r.get("review_type") or "review"
    return {
        # review_type is part of the identity so product / store / other review
        # types for the same product+review_id can never collide on upsert.
        "_id": doc_id(platform, product_id, review_type, review_id),
        **_common(d, product_id),
        "review_id": str(review_id),
        "review_type": review_type,
        "product_name": _product_entity(d).get("product_name"),
        "product_url": _first(_product_entity(d).get("product_url"), src.get("source_url")),
        "reviewer_name": r.get("reviewer_name"),
        "reviewer_id_hash": _first(r.get("reviewer_id_hash"),
                                   _hash(r["reviewer_name"]) if r.get("reviewer_name") else None),
        "reviewer_type": r.get("reviewer_type") or "customer",
        "reviewer_location": r.get("reviewer_location"),
        "country_code": _first(r.get("country_code"), src.get("country_code")),
        "title": r.get("title"),
        "review_text": r.get("review_text"),
        "language": r.get("language"),
        "rating": r.get("rating"),
        "review_date": r.get("posted_date"),
        "review_date_text": r.get("posted_relative"),
        "verified_purchase": r.get("verified_purchase"),
        "helpful_votes": r.get("helpful_count"),
        "images": r.get("images") or [],
        "videos": r.get("videos") or [],
        "content_hash": None,
        # An embedded review never went through its own dedup pass (same
        # reason content_hash above is None), so there's no real
        # duplicate_status to report here.
        "duplicate_status": None,
        "source_record_id": d.get("_id"),
        "platform_attributes": {k: v for k, v in r.items() if k not in _EMBEDDED_REVIEW_KEYS} or None,
    }


def _youtube_video_doc(d: dict) -> dict:
    src, content, author = d.get("source") or {}, d.get("content") or {}, d.get("author") or {}
    metrics = d.get("metrics") or {}
    eng = metrics.get("engagement") or {}
    prov, tenant = d.get("provenance") or {}, d.get("tenant") or {}
    pe = _product_entity(d)
    brands = [b.get("brand_name") for b in (d.get("entities") or {}).get("brands") or [] if b.get("brand_name")]
    video_id = str(_first(d.get("video_id"), src.get("source_item_id")))
    linked_pid = _first(d.get("linked_product_id"), src.get("parent_item_id"), pe.get("product_id"))
    transcript = d.get("transcript") or {}
    return {
        "_id": doc_id("youtube", video_id),
        "platform": "youtube",
        "video_id": video_id,
        "title": content.get("title"),
        "description": content.get("text"),
        "url": src.get("source_url"),
        "channel_id": d.get("channel_id"),
        "channel_title": author.get("display_name"),
        "channel_url": author.get("profile_url"),
        "published_at": src.get("published_at"),
        "duration": d.get("duration"),
        "thumbnail_url": next((u for u in _media(content, "image")), None),
        "thumbnails": d.get("thumbnails") or {},
        "tags": content.get("keywords") or [],
        "hashtags": content.get("hashtags") or [],
        "language": content.get("language"),
        "view_count": eng.get("views"),
        "like_count": eng.get("likes"),
        "comment_count": eng.get("comments"),
        "comments_fetched": d.get("comments_fetched", 0),
        "comments_disabled": bool(d.get("comments_disabled")),
        "linked_platform": d.get("linked_platform"),
        "linked_product_id": linked_pid,
        "linked_product_name": _first(d.get("linked_product_name"), pe.get("product_name")),
        "linked_product_ids": [linked_pid] if linked_pid else [],
        "brand": brands[0] if brands else None,
        # Sentiment computed by the YouTube mapper: per-video aggregate of the
        # comments plus title / description / transcript labels.
        "sentiment_summary": d.get("sentiment_summary"),
        "transcript_available": bool(transcript.get("available")),
        "transcript_language": transcript.get("language"),
        "transcript_sentiment": transcript.get("sentiment"),
        "tenant_id": tenant.get("tenant_id"),
        "project_id": tenant.get("project_id"),
        "marketplace": src.get("marketplace") or "youtube.com",
        "last_collection_run_id": prov.get("collection_run_id"),
        "last_scraped_at": src.get("collected_at"),
        "source_record_ids": [d.get("_id")],
    }


def _youtube_embedded_comment_docs(d: dict) -> list[dict]:
    """``youtube_comments`` rows for the comments a video record carries in
    ``reviews[]`` (each with its ``replies[]``), sentiment included. The
    mapper embeds comments in the video record instead of emitting separate
    ``youtube_comment`` records, so this is what fills the collection."""
    src, content = d.get("source") or {}, d.get("content") or {}
    prov, tenant = d.get("provenance") or {}, d.get("tenant") or {}
    pe = _product_entity(d)
    brands = [b.get("brand_name") for b in (d.get("entities") or {}).get("brands") or [] if b.get("brand_name")]
    video_id = str(_first(d.get("video_id"), src.get("source_item_id")))
    linked_pid = _first(d.get("linked_product_id"), src.get("parent_item_id"), pe.get("product_id"))
    common = {
        "platform": "youtube",
        "video_id": video_id,
        "video_title": content.get("title"),
        "video_url": src.get("source_url"),
        "linked_platform": d.get("linked_platform"),
        "linked_product_id": linked_pid,
        "linked_product_name": _first(d.get("linked_product_name"), pe.get("product_name")),
        "linked_product_ids": [linked_pid] if linked_pid else [],
        "brand": brands[0] if brands else None,
        "tenant_id": tenant.get("tenant_id"),
        "project_id": tenant.get("project_id"),
        "marketplace": src.get("marketplace") or "youtube.com",
        "last_collection_run_id": prov.get("collection_run_id"),
        "last_scraped_at": src.get("collected_at"),
        "source_record_id": d.get("_id"),
    }
    out: list[dict] = []
    for r in d.get("reviews") or []:
        if not isinstance(r, dict) or not r.get("review_id"):
            continue
        cid = str(r["review_id"])
        out.append({
            "_id": doc_id("youtube", video_id, cid),
            **common,
            "comment_id": cid,
            "parent_comment_id": None,
            "is_reply": False,
            "url": r.get("review_url"),
            "author_name": r.get("reviewer_name"),
            "author_username": r.get("reviewer_username"),
            "author_channel_id": r.get("reviewer_channel_id"),
            "author_channel_url": r.get("reviewer_profile_url"),
            "author_id_hash": r.get("reviewer_id_hash"),
            "author_is_creator": r.get("reviewer_type") == "creator",
            "text": r.get("review_text"),
            "language": r.get("language"),
            "hashtags": r.get("hashtags") or [],
            "like_count": r.get("like_count") or 0,
            "reply_count": r.get("comment_count") or 0,
            "published_at": _first(r.get("published_at"), r.get("posted_date")),
            "updated_at": r.get("updated_at"),
            "sentiment": r.get("sentiment"),
            "sentiment_label": (r.get("sentiment") or {}).get("label"),
        })
        for rep in r.get("replies") or []:
            if not isinstance(rep, dict) or not rep.get("reply_id"):
                continue
            rid = str(rep["reply_id"])
            out.append({
                "_id": doc_id("youtube", video_id, rid),
                **common,
                "comment_id": rid,
                "parent_comment_id": cid,
                "is_reply": True,
                "url": rep.get("reply_url"),
                "author_name": rep.get("reply_author_name"),
                "author_username": rep.get("reply_author_username"),
                "author_channel_id": rep.get("reply_author_channel_id"),
                "author_channel_url": rep.get("reply_author_channel_url"),
                "author_id_hash": rep.get("reply_author_id_hash"),
                "text": rep.get("reply_text"),
                "language": rep.get("language"),
                "hashtags": rep.get("hashtags") or [],
                "like_count": rep.get("like_count") or 0,
                "reply_count": rep.get("comment_count") or 0,
                "published_at": _first(rep.get("published_at"), rep.get("posted_date")),
                "sentiment": rep.get("sentiment"),
                "sentiment_label": (rep.get("sentiment") or {}).get("label"),
            })
    return out


def _youtube_comment_doc(d: dict) -> dict:
    src, content, author = d.get("source") or {}, d.get("content") or {}, d.get("author") or {}
    metrics = d.get("metrics") or {}
    eng = metrics.get("engagement") or {}
    prov, tenant = d.get("provenance") or {}, d.get("tenant") or {}
    pe = _product_entity(d)
    brands = [b.get("brand_name") for b in (d.get("entities") or {}).get("brands") or [] if b.get("brand_name")]
    video_id = str(_first(d.get("video_id"), src.get("parent_item_id")))
    comment_id = str(src.get("source_item_id"))
    linked_pid = _first(d.get("linked_product_id"), pe.get("product_id"))
    return {
        "_id": doc_id("youtube", video_id, comment_id),
        "platform": "youtube",
        "comment_id": comment_id,
        "video_id": video_id,
        "video_title": _first(d.get("video_title"), content.get("title")),
        "video_url": d.get("video_url"),
        "parent_comment_id": d.get("parent_comment_id"),
        "is_reply": bool(d.get("is_reply")),
        "url": src.get("source_url"),
        "author_name": author.get("display_name"),
        "author_channel_id": d.get("author_channel_id"),
        "author_channel_url": author.get("profile_url"),
        "author_id_hash": author.get("source_author_id_hash"),
        "text": content.get("text"),
        "language": content.get("language"),
        "hashtags": content.get("hashtags") or [],
        "like_count": eng.get("likes") or 0,
        "reply_count": eng.get("comments") or 0,
        "published_at": src.get("published_at"),
        "updated_at": src.get("updated_at"),
        "linked_platform": d.get("linked_platform"),
        "linked_product_id": linked_pid,
        "linked_product_name": _first(d.get("linked_product_name"), pe.get("product_name")),
        "linked_product_ids": [linked_pid] if linked_pid else [],
        "brand": brands[0] if brands else None,
        "tenant_id": tenant.get("tenant_id"),
        "project_id": tenant.get("project_id"),
        "marketplace": src.get("marketplace") or "youtube.com",
        "last_collection_run_id": prov.get("collection_run_id"),
        "last_scraped_at": src.get("collected_at"),
        "source_record_id": d.get("_id"),
    }


# ── social posts / comments (Instagram, Twitter — everything except YouTube,
# which keeps its own richer, video-specific collections above) ─────────────

def _social_post_doc(d: dict, platform: str) -> dict:
    """``<platform>_posts`` row for a top-level social post/mention record
    (Instagram post, Twitter/X tweet) -- the post-level counterpart of
    ``_youtube_video_doc`` for every social platform that previously routed
    straight to ``continue`` after only a ``social_users`` row, with no
    per-item collection at all for the post/comment content itself."""
    src, content, author = d.get("source") or {}, d.get("content") or {}, d.get("author") or {}
    metrics = d.get("metrics") or {}
    eng = metrics.get("engagement") or {}
    prov, tenant = d.get("provenance") or {}, d.get("tenant") or {}
    pe = _product_entity(d)
    rs = d.get("review_summary") or {}
    brands = [b.get("brand_name") for b in (d.get("entities") or {}).get("brands") or [] if b.get("brand_name")]
    post_id = str(src.get("source_item_id"))
    linked_pid = pe.get("product_id")
    return {
        "_id": doc_id(platform, post_id),
        "platform": platform,
        "post_id": post_id,
        "post_type": src.get("source_type"),
        "url": src.get("source_url"),
        "title": content.get("title"),
        "text": content.get("text"),
        "language": content.get("language"),
        "hashtags": content.get("hashtags") or [],
        "mentions": content.get("mentions") or [],
        "images": _media(content, "image"),
        "videos": _media(content, "video"),
        "published_at": src.get("published_at"),
        "author_name": author.get("display_name"),
        "author_username": author.get("username"),
        "author_profile_url": author.get("profile_url"),
        "author_id_hash": author.get("source_author_id_hash"),
        "author_follower_count": author.get("follower_count"),
        "author_verified": (
            author.get("verified") if author.get("verified") is not None
            else (author.get("badge") == "verified")
        ),
        # Set by Instagram's mapper (gated by ExtractionOptions.detect_influencers);
        # Twitter's mapper also sets these (see app/platforms/twitter/mapper.py).
        "author_is_influencer": author.get("is_influencer"),
        "author_influencer_tier": author.get("influencer_tier"),
        "author_type": author.get("author_type"),
        "like_count": eng.get("likes"),
        "comment_count": eng.get("comments"),
        "share_count": eng.get("shares"),
        "view_count": eng.get("views"),
        "comments_collected": rs.get("reviews_collected"),
        "comments_available": rs.get("top_level_reviews"),
        "replies_collected": rs.get("replies"),
        # Set by Instagram's mapper today (Twitter's not yet, see
        # app/schemas/record.py's STANDARD_SOCIAL_RECORD -- the key is kept
        # here so it is no longer dropped once Twitter starts setting it).
        "sentiment": content.get("sentiment"),
        "linked_product_id": linked_pid,
        "linked_product_name": pe.get("product_name"),
        "linked_product_ids": [linked_pid] if linked_pid else [],
        "brand": brands[0] if brands else None,
        "tenant_id": tenant.get("tenant_id"),
        "project_id": tenant.get("project_id"),
        "marketplace": src.get("marketplace"),
        "last_collection_run_id": prov.get("collection_run_id"),
        "last_scraped_at": src.get("collected_at"),
        "source_record_ids": [d.get("_id")],
    }


def _sentiment_label(c: dict) -> Any:
    s = c.get("sentiment")
    return s.get("label") if isinstance(s, dict) else s


def _social_comment_doc(
    platform: str, post_id: str, common: dict, c: dict, *, is_reply: bool, parent_id: str | None,
) -> dict | None:
    """One ``<platform>_comments`` row. Reads both the full comment shape
    (``review_id``/``reviewer_name``/``review_text``, used for every
    top-level comment, and by Instagram for nested replies too) and Twitter's
    slim ``replies[]`` shape (``reply_id``/``reply_author_name``/
    ``reply_text``) via fallback, so one function covers both platforms'
    embedded-reply conventions without assuming either one."""
    comment_id = _first(c.get("review_id"), c.get("reply_id"))
    if not comment_id:
        return None
    comment_id = str(comment_id)
    return {
        "_id": doc_id(platform, post_id, comment_id),
        **common,
        "comment_id": comment_id,
        "parent_comment_id": parent_id,
        "is_reply": is_reply,
        "author_name": _first(c.get("reviewer_name"), c.get("reply_author_name")),
        "author_username": c.get("reply_author_username"),
        "author_id_hash": c.get("reviewer_id_hash"),
        "author_location": c.get("reviewer_location"),
        "text": _first(c.get("review_text"), c.get("reply_text")),
        "language": c.get("language"),
        "posted_date": c.get("posted_date"),
        "like_count": c.get("like_count"),
        "comment_count": c.get("comment_count"),
        "repost_count": c.get("repost_count"),
        "view_count": c.get("view_count"),
        "images": c.get("images") or [],
        "videos": c.get("videos") or [],
        "sentiment": c.get("sentiment"),
        "sentiment_label": _sentiment_label(c),
    }


def _social_comment_docs(d: dict, platform: str, post_id: str) -> list[dict]:
    """``<platform>_comments`` rows for every comment/reply embedded in a
    post's ``reviews[]`` -- the comment-level counterpart of
    ``_youtube_embedded_comment_docs`` for every social platform besides
    YouTube. Handles both one level of nested replies (Instagram's own
    ``replies[]`` shape, identical to its top-level comments) and Twitter's
    slim nested-reply shape."""
    src = d.get("source") or {}
    prov, tenant = d.get("provenance") or {}, d.get("tenant") or {}
    common = {
        "platform": platform,
        "post_id": post_id,
        "post_url": src.get("source_url"),
        "tenant_id": tenant.get("tenant_id"),
        "project_id": tenant.get("project_id"),
        "marketplace": src.get("marketplace"),
        "last_collection_run_id": prov.get("collection_run_id"),
        "last_scraped_at": src.get("collected_at"),
        "source_record_id": d.get("_id"),
    }
    out: list[dict] = []
    for top in d.get("reviews") or []:
        if not isinstance(top, dict):
            continue
        parent_id = str(top.get("parent_comment_id")) if top.get("parent_comment_id") else None
        top_doc = _social_comment_doc(
            platform, post_id, common, top, is_reply=bool(parent_id), parent_id=parent_id,
        )
        if top_doc is not None:
            out.append(top_doc)
        root_id = str(_first(top.get("review_id"), "") or "") or None
        for rep in top.get("replies") or []:
            if not isinstance(rep, dict):
                continue
            rep_doc = _social_comment_doc(platform, post_id, common, rep, is_reply=True, parent_id=root_id)
            if rep_doc is not None:
                out.append(rep_doc)
    return out


def _news_mention_doc(d: dict) -> dict:
    """``news_mentions`` row for one news article (any provider) -- the
    news-domain counterpart of ``_social_post_doc`` for every other social
    platform; no comments/engagement exist for a news feed item, so this is
    considerably slimmer. Carries the News Intelligence module's extra
    fields (article type, relevance, dedup fingerprints, provider, matched
    queries) stored as ``extra="allow"`` attributes on the source record's
    own blocks -- additive, no schema change needed upstream."""
    src, content, author = d.get("source") or {}, d.get("content") or {}, d.get("author") or {}
    prov, tenant = d.get("provenance") or {}, d.get("tenant") or {}
    dedup, quality = d.get("deduplication") or {}, d.get("quality") or {}
    pe = _product_entity(d)
    brands = [b.get("brand_name") for b in (d.get("entities") or {}).get("brands") or [] if b.get("brand_name")]
    article_id = str(src.get("source_item_id"))
    linked_pid = pe.get("product_id")
    provider = src.get("provider") or "google_news"
    # article_id is already provider-qualified ("google_news:abc123"/
    # "gdelt:xyz") by the adapter, so it is globally unique on its own --
    # wrapping it again in doc_id() would double the provider prefix.
    return {
        "_id": article_id,
        "platform": "google_news",
        "provider": provider,
        "article_id": article_id,
        "title": content.get("title"),
        "snippet": content.get("text"),
        "url": src.get("source_url"),
        "canonical_url": dedup.get("canonical_url"),
        "url_fingerprint": dedup.get("url_fingerprint"),
        "title_fingerprint": dedup.get("title_fingerprint"),
        "duplicate_folded_count": dedup.get("duplicate_folded_count", 0),
        "source_name": author.get("display_name"),
        "source_url": author.get("profile_url"),
        "language": content.get("language"),
        "sentiment": content.get("sentiment"),
        "country_code": src.get("country_code"),
        "published_at": src.get("published_at"),
        "article_type": quality.get("article_type"),
        "relevance_score": quality.get("relevance_score"),
        "relevance_confidence": quality.get("relevance_confidence"),
        "relevance_reason": quality.get("relevance_reason"),
        "search_queries": prov.get("search_queries") or [],
        "query_groups": prov.get("query_groups") or [],
        "linked_product_id": linked_pid,
        "linked_product_name": pe.get("product_name"),
        "linked_product_ids": [linked_pid] if linked_pid else [],
        "brand": brands[0] if brands else None,
        "tenant_id": tenant.get("tenant_id"),
        "project_id": tenant.get("project_id"),
        "marketplace": src.get("marketplace"),
        "last_collection_run_id": prov.get("collection_run_id"),
        "last_scraped_at": src.get("collected_at"),
        # first_seen_at/last_seen_at: set generically by _upsert_op's own
        # $setOnInsert/$set pair (every collection gets this for free), so
        # it is deliberately not set here -- doing so would overwrite
        # first_seen_at on every re-scrape instead of only on first insert.
        "source_record_id": d.get("_id"),
    }


def _social_user_doc(d: dict) -> dict | None:
    """Social-media poster/commenter identity — one row per ``(platform, user_id)``
    stored in ``social_users`` instead of ``retailers``."""
    src = d.get("source") or {}
    platform = src.get("platform")
    ent = d.get("entities") or {}
    user = ent.get("user") or {}
    author = d.get("author") or {}
    tenant, prov = d.get("tenant") or {}, d.get("provenance") or {}
    pe = _product_entity(d)
    linked_pid = _first(d.get("linked_product_id"), pe.get("product_id"))

    user_id = _first(
        user.get("user_id"),
        user.get("username"),
        author.get("source_author_id_hash"),
        user.get("display_name"),
        author.get("display_name"),
    )
    if not user_id:
        return None
    user_id = str(user_id)

    return {
        "_id": doc_id(platform, user_id),
        "platform": platform,
        "user_id": user_id,
        "username": user.get("username"),
        "display_name": _first(user.get("display_name"), author.get("display_name")),
        "user_type": _first(user.get("user_type"), author.get("author_type")),
        "profile_url": _first(user.get("profile_url"), author.get("profile_url")),
        "avatar_url": user.get("avatar_url"),
        "follower_count": _first(user.get("follower_count"), author.get("follower_count")),
        "verified": user.get("verified"),
        "bio": user.get("bio"),
        "location": _first(user.get("location"), author.get("location")),
        "author_id_hash": _first(user.get("source_author_id_hash"), author.get("source_author_id_hash")),
        "linked_product_ids": [linked_pid] if linked_pid else [],
        "marketplace": src.get("marketplace"),
        "tenant_id": tenant.get("tenant_id"),
        "project_id": tenant.get("project_id"),
        "last_collection_run_id": prov.get("collection_run_id"),
        "last_scraped_at": src.get("collected_at"),
        "source_record_ids": [d.get("_id")],
    }


# ── entry point ─────────────────────────────────────────────────────────────

def split_records(records: list[SocialMentionRecord | dict]) -> dict[str, list[dict]]:
    """Return per-collection documents de-duplicated by ``_id`` within the batch.
    E-commerce records route to ``products`` / ``retailers`` / ``reviews``;
    social-platform records (YouTube, Instagram, Twitter, Facebook) route
    poster profiles to ``social_users`` and content to social collections.
    Rejected records are skipped."""
    products: dict[str, dict] = {}
    retailers: dict[str, dict] = {}
    reviews: dict[str, dict] = {}
    youtube_videos: dict[str, dict] = {}
    youtube_comments: dict[str, dict] = {}
    news_mentions: dict[str, dict] = {}
    social_users: dict[str, dict] = {}
    social_posts: dict[str, dict[str, dict]] = {}
    social_comments: dict[str, dict[str, dict]] = {}

    # Listings/posts first, so product/retailer/user docs prefer richer primary
    # records and are only gap-filled from comments/reviews.
    dicts = [r.to_mongo() if isinstance(r, SocialMentionRecord) else r for r in records]
    dicts.sort(
        key=lambda d: (
            d.get("record_type") != RECORD_TYPE_LISTING,
            str((d.get("source") or {}).get("source_type") or "").endswith("comment"),
        )
    )

    for d in dicts:
        if (d.get("quality") or {}).get("status") == "rejected":
            continue
        src = d.get("source") or {}
        platform = src.get("platform")
        if not platform:
            continue

        if is_social_platform(platform):
            su = _social_user_doc(d)
            if su is not None:
                social_users[su["_id"]] = _merge(social_users[su["_id"]], su) if su["_id"] in social_users else su
            if platform == "youtube":
                if src.get("source_type") == "youtube_video":
                    yv = _youtube_video_doc(d)
                    youtube_videos.setdefault(yv["_id"], yv)
                    for yc in _youtube_embedded_comment_docs(d):
                        youtube_comments.setdefault(yc["_id"], yc)
                elif src.get("source_type") == "youtube_comment":
                    yc = _youtube_comment_doc(d)
                    youtube_comments.setdefault(yc["_id"], yc)
            elif platform == "google_news":
                nm = _news_mention_doc(d)
                news_mentions.setdefault(nm["_id"], nm)
            else:
                # Instagram/Twitter (and future Facebook): a top-level
                # post/mention record, with its comments embedded in
                # reviews[] the same way YouTube embeds comments under a
                # video record. Previously these never reached a per-item
                # collection at all -- only the social_users row above.
                post_id = str(src.get("source_item_id"))
                sp = _social_post_doc(d, platform)
                posts = social_posts.setdefault(platform, {})
                posts.setdefault(sp["_id"], sp)
                comments = social_comments.setdefault(platform, {})
                for sc in _social_comment_docs(d, platform, post_id):
                    comments.setdefault(sc["_id"], sc)
            continue

        pid = _product_id(d)

        p = _product_doc(d, pid)
        products[p["_id"]] = _merge(products[p["_id"]], p) if p["_id"] in products else p

        rt = _retailer_doc(d)
        retailers[rt["_id"]] = _merge(retailers[rt["_id"]], rt) if rt["_id"] in retailers else rt

        if d.get("record_type") == RECORD_TYPE_LISTING:
            for r in d.get("reviews") or []:
                if isinstance(r, dict):
                    rv = _review_doc_from_embedded(d, pid, r)
                    reviews.setdefault(rv["_id"], rv)
        else:
            rv = _review_doc_from_record(d, pid)
            reviews.setdefault(rv["_id"], rv)

    result = {
        "products": list(products.values()),
        "retailers": list(retailers.values()),
        "reviews": list(reviews.values()),
        "youtube_videos": list(youtube_videos.values()),
        "youtube_comments": list(youtube_comments.values()),
        "news_mentions": list(news_mentions.values()),
        "social_users": list(social_users.values()),
    }
    # Per-platform post/comment collections (instagram_posts, twitter_posts,
    # ...), named after the YouTube pair above -- only emitted for a platform
    # that actually produced any, so an untouched Mongo deployment gains no
    # empty collections.
    for platform, posts in social_posts.items():
        result[f"{platform}_posts"] = list(posts.values())
    for platform, comments in social_comments.items():
        result[f"{platform}_comments"] = list(comments.values())
    return result
