from __future__ import annotations

from app.core.config import settings
from app.core.logging import get_logger
from app.core.periods import resolve_window
from app.platforms import common
from app.platforms.base import PlatformAdapter, ScrapeResult
from app.platforms.walmart import mapper
from app.platforms.walmart.engine import EngineConfig, WalmartEngine
from app.platforms.walmart.options import WalmartOptions, config_schema
from app.schemas.config_schema import PlatformConfigSchema
from app.schemas.record import SocialMentionRecord
from app.schemas.scraping import ScrapeJobRequest

_log = get_logger("walmart.adapter")


class WalmartAdapter(PlatformAdapter):
    name = "walmart"
    supports_incremental = True

    def config_schema(self) -> PlatformConfigSchema:
        return config_schema()

    def validate_options(self, raw: dict) -> WalmartOptions:
        return WalmartOptions(**(raw or {}))

    async def scrape(
        self, request: ScrapeJobRequest, options: WalmartOptions, run_id: str, hooks=None
    ) -> ScrapeResult:
        engine = WalmartEngine(self._engine_config(request, options, run_id))
        engine.hooks = hooks
        engine.emit_filter = lambda m: self._passes_filters(m, request)
        models = await engine.run()
        kept = [m for m in models if self._passes_filters(m, request)]
        _log.info("event=scrape_done extracted=%d kept_after_filters=%d pages=%d",
                  len(models), len(kept), engine.pages_processed)
        return ScrapeResult(
            raw_products=kept,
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
        self, request: ScrapeJobRequest, options: WalmartOptions, run_id: str = "",
    ) -> EngineConfig:
        search = request.search
        terms = [search.product]
        if search.brand:
            terms.append(search.brand)
        terms.extend(search.keywords)
        opts = request.scraping_options
        window_start, _window_end = resolve_window(opts.date_range)
        return EngineConfig(
            job_id=run_id,
            search_text=" ".join(t for t in terms if t).strip(),
            marketplace=search.marketplace,
            exclude_keywords=request.filters.exclude_keywords,
            max_pages=opts.max_pages,
            max_products=opts.max_products,
            fetch_reviews=True,
            review_sort=options.review_sort.value,
            review_window_start=window_start,
            headless=settings.browser_headless,
            browser_channel=settings.browser_channel,
            chrome_profile_dir=settings.profile_for("walmart"),
            nav_timeout_ms=settings.nav_timeout_ms,
            debug_dir=settings.debug_dir,
            product_concurrency=settings.walmart_product_concurrency,
            captcha_wait_seconds=settings.captcha_wait_seconds,
            product_delay_range=(settings.walmart_product_delay_min_seconds,
                                 settings.walmart_product_delay_max_seconds),
            review_page_delay_range=(settings.walmart_review_page_delay_min_seconds,
                                     settings.walmart_review_page_delay_max_seconds),
        )

    def _passes_filters(self, model: dict, request: ScrapeJobRequest) -> bool:
        filters = request.filters
        selling = (model.get("price", {}) or {}).get("selling_price")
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
            return False  # a different model/generation than the one requested
        if common.is_accessory_listing(product_name, request.search):
            return False  # case/charger/screen-guard listing, not the product itself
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
                "review_sort": options.review_sort.value,
            },
            "actual": {
                "products_discovered": len(models),
                "products_kept": len(kept),
                "search_pages_processed": pages_processed,
            },
            "filters_applied": {
                "price_range": ("applied_at_source_in_display_currency"
                                if filters.min_price is not None or filters.max_price is not None else "not_requested"),
                "exclude_keywords": "applied" if filters.exclude_keywords else "not_requested",
                "date_range": "applied_on_review_published_date",
            },
            "notes": {
                "currency": "prices preserved in source/display currency (USD); no conversion performed",
                "anti_bot": "Walmart uses a press-and-hold / captcha gate that is detected and skipped, never bypassed",
            },
        }
