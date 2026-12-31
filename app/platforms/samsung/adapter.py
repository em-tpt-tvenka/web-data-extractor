from __future__ import annotations

from app.core.config import settings
from app.core.logging import get_logger
from app.core.periods import resolve_window
from app.platforms import common
from app.platforms.base import PlatformAdapter, ScrapeResult
from app.platforms.samsung import mapper
from app.platforms.samsung.engine import EngineConfig, SamsungEngine
from app.platforms.samsung.options import SamsungOptions, config_schema
from app.schemas.config_schema import PlatformConfigSchema
from app.schemas.record import SocialMentionRecord
from app.schemas.scraping import ScrapeJobRequest

_log = get_logger("samsung.adapter")


class SamsungAdapter(PlatformAdapter):
    name = "samsung"
    supports_incremental = True

    def config_schema(self) -> PlatformConfigSchema:
        return config_schema()

    def validate_options(self, raw: dict) -> SamsungOptions:
        return SamsungOptions(**(raw or {}))

    async def scrape(
        self, request: ScrapeJobRequest, options: SamsungOptions, run_id: str, hooks=None
    ) -> ScrapeResult:
        engine = SamsungEngine(self._engine_config(request, options, run_id))
        engine.hooks = hooks
        engine.emit_filter = lambda m: self._passes_filters(m, request)
        models = await engine.run()
        kept = [m for m in models if self._passes_filters(m, request)]
        _log.info("event=scrape_done extracted=%d kept_after_filters=%d pages=%d blocked=%s",
                  len(models), len(kept), engine.pages_processed, bool(engine.blocked_reason))
        warnings = []
        if engine.blocked_reason:
            warnings.append(
                f"a CAPTCHA/interstitial could not be resolved ({engine.blocked_reason}); remaining "
                "candidates were skipped rather than repeatedly hitting the same wall - partial "
                "results kept"
            )
        return ScrapeResult(
            raw_products=kept,
            warnings=warnings,
            run_meta=self._run_meta(request, options, models, kept, engine.pages_processed),
        )

    def to_records(
        self, result: ScrapeResult, request: ScrapeJobRequest, run_id: str
    ) -> list[SocialMentionRecord]:
        records: list[SocialMentionRecord] = []
        for model in result.raw_products:
            records.extend(mapper.build_records(model, request, run_id))
        return records

    def _engine_config(
        self, request: ScrapeJobRequest, options: SamsungOptions, run_id: str = "",
    ) -> EngineConfig:
        search = request.search
        terms = [search.product]
        if search.brand:
            terms.append(search.brand)
        terms.extend(search.keywords)
        search_text = " ".join(t for t in terms if t).strip()

        opts = request.scraping_options
        window_start, _window_end = resolve_window(opts.date_range)
        tuning: dict = {}
        if options.variant_detail_concurrency is not None:
            tuning["variant_detail_concurrency"] = options.variant_detail_concurrency
        if options.max_sibling_variant_pages is not None:
            tuning["max_sibling_variant_pages"] = options.max_sibling_variant_pages
        return EngineConfig(
            job_id=run_id,
            search_text=search_text,
            base_url=settings.samsung_base_url,
            category=options.category,
            exclude_keywords=request.filters.exclude_keywords,
            max_pages=opts.max_pages,
            max_products=opts.max_products,
            fetch_reviews=True,
            review_window_start=window_start,
            headless=settings.browser_headless,
            browser_channel=settings.browser_channel,
            chrome_profile_dir=settings.profile_for("samsung"),
            nav_timeout_ms=settings.nav_timeout_ms,
            bv_api_url=settings.samsung_bv_api_url,
            bv_passkey=settings.samsung_bv_passkey,
            debug_dir=settings.debug_dir,
            product_concurrency=settings.samsung_product_concurrency,
            block_heavy_resources=(options.block_heavy_resources
                                   if options.block_heavy_resources is not None
                                   else settings.samsung_block_heavy_resources),
            **tuning,
        )

    def _passes_filters(self, model: dict, request: ScrapeJobRequest) -> bool:
        filters = request.filters
        price = model.get("price", {}) or {}
        selling = price.get("selling_price")

        if filters.min_price is not None and selling is not None and selling < float(filters.min_price):
            return False
        if filters.max_price is not None and selling is not None and selling > float(filters.max_price):
            return False
        if filters.exclude_keywords:
            name = (model.get("product_name") or "").lower()
            if any(k.lower() in name for k in filters.exclude_keywords if k):
                return False

        product_name = model.get("product_name")
        if not common.matches_requested_model(product_name, request.search):
            return False
        if common.is_accessory_listing(product_name, request.search):
            return False
        return True

    def _run_meta(self, request, options, models, kept, pages_processed) -> dict:
        opts = request.scraping_options
        filters = request.filters
        return {
            "requested": {
                "max_products": opts.max_products,
                "max_pages": opts.max_pages,
                "date_range": opts.date_range.type.value,
                "currency": filters.currency,
                "min_price": float(filters.min_price) if filters.min_price is not None else None,
                "max_price": float(filters.max_price) if filters.max_price is not None else None,
                "exclude_keywords": filters.exclude_keywords,
                "category": options.category,
                "variant_detail_concurrency": options.variant_detail_concurrency,
                "max_sibling_variant_pages": options.max_sibling_variant_pages,
                "block_heavy_resources": options.block_heavy_resources,
            },
            "actual": {
                "products_discovered": len(models),
                "products_kept": len(kept),
                "search_pages_processed": pages_processed,
            },
            "filters_applied": {
                "brand_gate": "samsung_only (non-Samsung brand queries return empty)",
                "price_range": (
                    "applied_at_source_in_display_currency"
                    if filters.min_price is not None or filters.max_price is not None
                    else "not_requested"
                ),
                "exclude_keywords": "applied" if filters.exclude_keywords else "not_requested",
                "date_range": "applied_on_review_published_date",
            },
            "notes": {
                "currency": "prices preserved in source/display currency (INR); no conversion performed",
                "reviews": ("Bazaarvoice reviews are fetched via the passkey + product id read "
                            "from the product page and paginated to a hard safety ceiling of 60 "
                            "pages (6000 reviews). JSON-LD review nodes are merged in."),
                "max_pages": ("not supported on Samsung: discovery is single-page-per-tier by design "
                              "(aisearch is one SPA call, the category listing and each sitemap are "
                              "one fetch each) -- there is no pagination query parameter to drive with "
                              "this value. Use max_products to bound how many results are kept."),
            },
        }
