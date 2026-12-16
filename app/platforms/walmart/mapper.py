from __future__ import annotations

import hashlib
from datetime import date, datetime, timezone

from app.core import identifiers
from app.core.logging import get_logger
from app.core.periods import in_window, resolve_window
from app.platforms.categories import RECORD_TYPE_LISTING, RECORD_TYPE_MENTION
from app.platforms.common import canonical_ids, detect_spec_conflicts, effective_prices, media_items as _media_items
from app.processing.language import detect_language, detect_languages
from app.schemas.record import (
    AuthorBlock,
    AvailabilityBlock,
    BrandEntity,
    CampaignBlock,
    Capacity,
    CommercialBlock,
    ContentBlock,
    DeduplicationBlock,
    DeliveryBlock,
    EntitiesBlock,
    LifecycleBlock,
    LocationBlock,
    MetricsBlock,
    MoneyAmount,
    PriceBlock,
    PriceRangeBlock,
    ProductAttributesBlock,
    ProductEntity,
    PromotionBlock,
    ProvenanceBlock,
    QualityBlock,
    RatingMetric,
    RetailerEntity,
    SocialMentionRecord,
    SourceBlock,
    TaxonomyBlock,
    TenantBlock,
    WarrantyBlock,
)
from app.schemas.scraping import ScrapeJobRequest

PLATFORM = "walmart"
CONNECTOR_NAME = "walmart_connector"
CONNECTOR_VERSION = "1.0.0"
NORMALIZER_VERSION = "1.0.0"
_UNASSIGNED = "__unassigned__"

_log = get_logger("walmart.mapper")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash(*parts: str) -> str:
    return hashlib.sha256("|".join(p or "" for p in parts).encode()).hexdigest()


def _money(amount, currency) -> MoneyAmount | None:
    return MoneyAmount(amount=amount, currency=currency) if amount is not None else None


def _placeholder_tenant() -> TenantBlock:
    return TenantBlock(tenant_id=_UNASSIGNED, project_id=_UNASSIGNED)


def _provenance(run_id: str) -> ProvenanceBlock:
    return ProvenanceBlock(
        collection_run_id=run_id, connector_name=CONNECTOR_NAME,
        connector_version=CONNECTOR_VERSION, normalizer_version=NORMALIZER_VERSION,
        ingestion_timestamp=_now_iso(),
    )


class _ProductContext:
    def __init__(self, model: dict):
        self.model = model
        self.product_id = model.get("product_id") or "product"
        self.subject = model.get("product_name")
        self.product_url = model.get("url")
        self.description = model.get("description")
        self.scraped_at = model.get("scraped_at") or _now_iso()
        self.brand = model.get("brand")
        self.model_number = model.get("model_number")
        self.price = model.get("price", {}) or {}
        self.currency = self.price.get("currency") or "USD"
        self.ratings = model.get("ratings", {}) or {}
        self.color = model.get("color")
        self.capacity = model.get("capacity")
        self.variants = model.get("variants", {}) or {}
        self.manufacturer = model.get("manufacturer")
        self.delivery = model.get("delivery", {}) or {}
        self.warranty = model.get("warranty", {}) or {}
        self.seller = model.get("seller", {}) or {}

    def entities(self) -> EntitiesBlock:
        brands = [BrandEntity(brand_name=self.brand)] if self.brand else []
        canonical_product_id, variant_key = canonical_ids(
            self.brand, self.subject, self.capacity, self.color)
        # Walmart Marketplace has real third-party sellers alongside
        # first-party Walmart stock, so the retailer record identifies that
        # actual seller rather than "Walmart" as one shared entity for every
        # product. seller_id (sellerId/catalogSellerId) is preferred when the
        # product JSON exposed one; a name-only signal (from either the JSON
        # or the "Sold and shipped by ..." page-text fallback -- see
        # parsing.seller_info/seller_from_text) gets a stable derived id,
        # same approach as Flipkart's equivalent fix (which also has no
        # numeric seller id available). Items genuinely sold by Walmart
        # itself fall back to the platform id.
        seller_id, seller_name = self.seller.get("seller_id"), self.seller.get("name") or self.seller.get("seller_name")
        third_party_name = seller_name if seller_name and seller_name != "Walmart" else None
        # Neither the product JSON's seller_info() nor the DOM-text
        # seller_from_text() fallback found a seller: this falls back to
        # Walmart-direct, but a genuine third-party listing could be silently
        # misattributed this way with nothing in the record to flag it as a
        # guess rather than a confirmed signal -- so record that explicitly
        # (RetailerEntity allows extra fields) instead of defaulting silently.
        low_confidence = not seller_id and not third_party_name
        retailer_id = seller_id or (("wmt-" + _hash(third_party_name.strip().lower())[:16])
                                    if third_party_name else None) or "RETAILER_WALMART"
        return EntitiesBlock(
            brands=brands,
            products=[ProductEntity(product_id=self.product_id, product_name=self.subject,
                                    model_number=self.model_number, product_url=self.product_url,
                                    canonical_product_id=canonical_product_id, variant_key=variant_key)],
            retailer=RetailerEntity(
                retailer_id=retailer_id,
                retailer_name=seller_name or "Walmart",
                marketplace="walmart.com",
                marketplace_name="Walmart",
                seller_id=seller_id,
                seller_name=seller_name,
                **({"attribution_confidence": "low"} if low_confidence else {}),
            ),
        )

    def product_attributes(self) -> ProductAttributesBlock:
        return ProductAttributesBlock(
            model_number=self.model_number,
            color=self.color,
            capacity=Capacity(**self.capacity) if self.capacity else None,
            variants=self.variants,
            manufacturer=self.manufacturer,
            specifications=self.model.get("specifications", {}) or {},
        )

    def _aggregate_availability(self) -> str | None:
        """The parent record's own status.

        Flipkart has this same method compute "partially_available" from a
        real per-variant variant_details list (its engine visits each
        sibling variant's own page to build it). Walmart's engine has no
        equivalent producer -- nothing here ever writes "variant_details" --
        so that branch was always unreachable dead code copied over without
        its producer; removed rather than built blind, since the Walmart
        detail-parsing field paths this would depend on are themselves
        unverified against a live payload (see parsing.py's extract_variants/
        manufacturer_info/etc.)."""
        return self.model.get("availability")

    def commercial(self) -> CommercialBlock:
        selling = self.price.get("selling_price")
        original = self.price.get("original_price")
        disc_amt = disc_pct = None
        if original and selling and original > selling:
            disc_amt = round(original - selling, 2)
            disc_pct = round(disc_amt / original * 100, 2)
        is_promo = bool(disc_amt)

        # Flipkart's commercial() builds a real price_range from each sibling
        # variant's own scraped price (its engine visits every variant page
        # to populate variant_details). Walmart's engine has no equivalent
        # producer -- "variant_details" is never written anywhere here -- so
        # this was always unreachable dead code; see _aggregate_availability
        # above for why it's removed rather than built against an unverified
        # parsing path.
        price_range_block = PriceRangeBlock(currency=self.currency)

        delivery_block = None
        if self.delivery:
            free = self.delivery.get("free_delivery")
            delivery_block = DeliveryBlock(
                delivery_charge=_money(0, self.currency) if free else None,
                estimated_delivery_date=self.delivery.get("estimated_delivery_date"),
                delivery_type="free_delivery" if free else ("standard" if self.delivery.get("delivery_text") else None),
            )

        warranty_block = None
        if self.warranty.get("duration_months") or self.warranty.get("warranty_type"):
            warranty_block = WarrantyBlock(
                duration_months=self.warranty.get("duration_months"),
                warranty_type=self.warranty.get("warranty_type"),
            )

        offers_detail = {}
        if self.delivery.get("delivery_text"):
            offers_detail["delivery_text"] = self.delivery["delivery_text"]
        if self.warranty.get("warranty_text"):
            offers_detail["warranty_text"] = self.warranty["warranty_text"]
        if self.manufacturer and self.manufacturer.get("country_of_origin"):
            offers_detail["country_of_origin"] = self.manufacturer["country_of_origin"]

        # Bank offers / exchange offers / no-cost EMI are not a concept for
        # general US retail, and Walmart coupons have no reliably-confirmed
        # field yet - all three stay None rather than guessed.
        ep = effective_prices(selling, self.currency, bank_offer_amount=None,
                              coupon_amount=None, exchange_amount=None)

        return CommercialBlock(
            price=PriceBlock(
                listed_price=_money(original or selling, self.currency),
                selling_price=_money(selling, self.currency),
                original_price=_money(original, self.currency),
                discount_amount=disc_amt,
                discount_percentage=disc_pct,
                price_type="promotional" if is_promo else "regular",
                price_observed_at=self.scraped_at,
                bank_offer_adjusted_price=MoneyAmount(**ep["bank_offer_adjusted_price"])
                if ep["bank_offer_adjusted_price"] else None,
                coupon_adjusted_price=MoneyAmount(**ep["coupon_adjusted_price"])
                if ep["coupon_adjusted_price"] else None,
                exchange_adjusted_price=MoneyAmount(**ep["exchange_adjusted_price"])
                if ep["exchange_adjusted_price"] else None,
                final_effective_price=MoneyAmount(**ep["final_effective_price"])
                if ep["final_effective_price"] else None,
            ),
            price_range=price_range_block,
            promotion=PromotionBlock(is_promotional=is_promo),
            availability=AvailabilityBlock(status=self._aggregate_availability()),
            delivery=delivery_block,
            warranty=warranty_block,
            offers_detail=offers_detail or None,
        )

    def taxonomy(self, request: ScrapeJobRequest) -> TaxonomyBlock:
        category = request.search.product
        has = bool(category)
        return TaxonomyBlock(
            category=category,
            mapping_method="search_derived" if has else "unmapped",
            mapping_status="mapped" if has else "unmapped",
        )


def _review_record(ctx: _ProductContext, review: dict, request: ScrapeJobRequest, run_id: str,
                   language: str | None = None) -> SocialMentionRecord:
    text = (review.get("review_text") or "").strip() or None
    title = (review.get("title") or "").strip() or None
    reviewer = (review.get("reviewer_name") or "").strip() or None
    posted = review.get("posted_date")
    rating = review.get("rating")
    original = review.get("review_id")
    # STORE-2: see app/platforms/bestbuy/mapper.py's identical fix for why
    # (full text + product_id, matching Amazon/Alibaba/Samsung's existing
    # pattern) and app/tools/migrate_review_ids.py for reconciling ids the
    # old (weaker) formula already produced in storage.
    source_item_id = str(original) if original else "gen:" + _hash(
        ctx.product_id, "review", reviewer or "", posted or "", text or "")
    content_hash = identifiers.content_hash(ctx.product_id, "review", text or "", reviewer or "", posted or "")
    record_id = identifiers.record_id(PLATFORM)

    return SocialMentionRecord(
        _id=record_id,
        record_type=RECORD_TYPE_MENTION,
        tenant=_placeholder_tenant(),
        source=SourceBlock(
            platform=PLATFORM, channel="ecommerce_review", source_type="review",
            source_item_id=source_item_id, source_url=ctx.product_url, parent_item_id=ctx.product_id,
            published_at=posted, collected_at=ctx.scraped_at, country_code="US",
            marketplace=request.search.marketplace,
        ),
        content=ContentBlock(
            title=title, text=text, language=language, original_language=language,
            content_type="review", media=_media_items(review.get("photos"), None),
        ),
        entities=ctx.entities(),
        taxonomy=ctx.taxonomy(request),
        product_attributes=ctx.product_attributes(),
        commercial=ctx.commercial(),
        metrics=MetricsBlock(
            rating=RatingMetric(value=rating) if rating is not None else None,
            helpful_votes=review.get("helpful_count"),
        ),
        author=AuthorBlock(
            source_author_id_hash=_hash(reviewer) if reviewer else None,
            display_name=reviewer, author_type="customer",
            is_verified_purchase=bool(review.get("verified_purchase", False)),
        ),
        location=LocationBlock(country_code="US", location_precision="country"),
        campaign=CampaignBlock(),
        deduplication=DeduplicationBlock(content_hash=content_hash, canonical_record_id=record_id),
        provenance=_provenance(run_id),
        quality=QualityBlock(),
        lifecycle=LifecycleBlock(first_seen_at=ctx.scraped_at, last_seen_at=ctx.scraped_at),
    )


def _listing_record(ctx: _ProductContext, request: ScrapeJobRequest, run_id: str) -> SocialMentionRecord:
    content_hash = identifiers.content_hash(ctx.product_id, ctx.subject or "")
    record_id = identifiers.record_id(PLATFORM)
    rating = ctx.ratings.get("average_rating")
    attrs = ctx.product_attributes()
    spec_conflicts = detect_spec_conflicts(ctx.subject, attrs.specifications)

    return SocialMentionRecord(
        _id=record_id,
        record_type=RECORD_TYPE_LISTING,
        tenant=_placeholder_tenant(),
        source=SourceBlock(
            platform=PLATFORM, channel="ecommerce_listing", source_type="product",
            source_item_id=ctx.product_id, source_url=ctx.product_url, collected_at=ctx.scraped_at,
            country_code=None, marketplace=request.search.marketplace,
        ),
        content=ContentBlock(
            title=ctx.subject, text=ctx.description or ctx.subject,
            language=detect_language(ctx.description or ctx.subject),
            content_type="product_listing",
            media=_media_items(ctx.model.get("images"), ctx.model.get("videos")),
        ),
        entities=ctx.entities(),
        taxonomy=ctx.taxonomy(request),
        product_attributes=attrs,
        commercial=ctx.commercial(),
        metrics=MetricsBlock(
            rating=RatingMetric(value=rating) if rating is not None else None,
            review_count=ctx.ratings.get("total_reviews"),
        ),
        author=AuthorBlock(),
        location=LocationBlock(),
        campaign=CampaignBlock(),
        deduplication=DeduplicationBlock(content_hash=content_hash, canonical_record_id=record_id),
        provenance=_provenance(run_id),
        quality=QualityBlock(validation_errors=spec_conflicts) if spec_conflicts else QualityBlock(),
        lifecycle=LifecycleBlock(first_seen_at=ctx.scraped_at, last_seen_at=ctx.scraped_at),
    )


def build_records(model: dict, request: ScrapeJobRequest, run_id: str) -> list[SocialMentionRecord]:
    ctx = _ProductContext(model)
    records: list[SocialMentionRecord] = [_listing_record(ctx, request, run_id)]
    window = resolve_window(request.scraping_options.date_range)

    kept_reviews = []
    for review in model.get("reviews", []) or []:
        posted = review.get("posted_date")
        pd = None
        if posted:
            try:
                pd = date.fromisoformat(posted)
            except ValueError:
                pd = None
        if in_window(pd, window):
            kept_reviews.append(review)

    # STORE-11: one batched detection over the kept set (parallel for large
    # review counts), instead of one detect_language() call per review.
    languages = detect_languages(
        [(r.get("review_text") or "").strip() or (r.get("title") or "").strip() or None for r in kept_reviews]
    )
    for review, language in zip(kept_reviews, languages):
        try:
            records.append(_review_record(ctx, review, request, run_id, language=language))
        except Exception as exc:
            _log.warning("event=review_map_failed product=%s error=%s", ctx.product_id, exc)

    return records
