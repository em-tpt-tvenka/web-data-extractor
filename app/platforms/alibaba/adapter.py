from __future__ import annotations

import re

from app.core.config import settings
from app.core.logging import get_logger
from app.platforms.alibaba import mapper
from app.platforms.alibaba.engine import AlibabaEngine, EngineConfig
from app.platforms.alibaba.options import AlibabaOptions, SupplierType, config_schema
from app.platforms.alibaba.parsing import parse_moq, resolve_price
from app.platforms.base import PlatformAdapter, ScrapeResult
from app.platforms.common import country_code, is_accessory_listing, matches_requested_model
from app.schemas.config_schema import PlatformConfigSchema
from app.schemas.record import SocialMentionRecord
from app.schemas.scraping import ScrapeJobRequest

_log = get_logger("alibaba.adapter")

# Active ISO-4217 currency codes (alphabetic), so a mistyped-but-3-letter
# value (e.g. "USR") isn't accepted as valid and silently disables price
# filtering downstream (an unmatched currency degrades gracefully to "cannot
# compare, keep product" rather than erroring loudly).
_ISO_4217_CURRENCIES = frozenset("""
    AED AFN ALL AMD ANG AOA ARS AUD AWG AZN
    BAM BBD BDT BGN BHD BIF BMD BND BOB BOV BRL BSD BTN BWP BYN BZD
    CAD CDF CHE CHF CHW CLF CLP CNY COP COU CRC CUC CUP CVE CZK
    DJF DKK DOP DZD
    EGP ERN ETB EUR
    FJD FKP
    GBP GEL GHS GIP GMD GNF GTQ GYD
    HKD HNL HTG HUF
    IDR ILS INR IQD IRR ISK
    JMD JOD JPY
    KES KGS KHR KMF KPW KRW KWD KYD KZT
    LAK LBP LKR LRD LSL LYD
    MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN
    NAD NGN NIO NOK NPR NZD
    OMR
    PAB PEN PGK PHP PKR PLN PYG
    QAR
    RON RSD RUB RWF
    SAR SBD SCR SDG SEK SGD SHP SLE SLL SOS SRD SSP STN SVC SYP SZL
    THB TJS TMT TND TOP TRY TTD TWD TZS
    UAH UGX USD USN UYI UYU UYW UZS
    VED VES VND VUV
    WST
    XAF XAG XAU XBA XBB XBC XBD XCD XDR XOF XPD XPF XPT XSU XTS XUA XXX
    YER
    ZAR ZMW ZWG ZWL
""".split())


class AlibabaAdapter(PlatformAdapter):
    name = "alibaba"
    supports_incremental = True

    def config_schema(self) -> PlatformConfigSchema:
        return config_schema()

    def validate_options(self, raw: dict) -> AlibabaOptions:
        return AlibabaOptions(**(raw or {}))

    def validate_request(self, request: ScrapeJobRequest) -> None:
        """Reject jobs aimed at another site before they are queued (as Amazon
        rejects unsupported marketplaces). Alibaba has one global storefront."""
        domain = re.sub(r"^(https?://)?(www\.)?", "", (request.search.marketplace or "").strip().lower())
        domain = domain.split("/")[0]
        if domain not in ("alibaba.com", "alibaba"):
            raise ValueError(
                f"unsupported Alibaba marketplace {request.search.marketplace!r}; use 'alibaba.com'"
            )
        currency = request.filters.currency
        if currency and currency.strip().upper() not in _ISO_4217_CURRENCIES:
            raise ValueError(f"filters.currency {currency!r} must be an ISO-4217 code such as 'USD'")

    async def scrape(
        self, request: ScrapeJobRequest, options: AlibabaOptions, run_id: str, hooks=None
    ) -> ScrapeResult:
        # Per-run tally -- the adapter is a shared singleton, so run state can't live on self.
        reject_counts: dict[str, int] = {}
        engine = AlibabaEngine(self._engine_config(request, options, reject_counts, run_id))
        engine.hooks = hooks
        models = await engine.run()
        kept = [m for m in models if self._passes_filters(m, request, options)]
        _log.info("event=scrape_done extracted=%d kept_after_filters=%d pages=%d failures=%d",
                  len(models), len(kept), engine.pages_processed, len(engine.failures))
        warnings = [f"{f['product_id']}: {f['error']}" for f in engine.failures]
        if not kept and reject_counts:
            warnings.append("no product matched the request filters; rejected by reason: "
                            + ", ".join(f"{k}={v}" for k, v in sorted(reject_counts.items(), key=lambda kv: -kv[1]))
                            + " (widen the filters or raise max_pages)")
        if engine.aborted:
            warnings.append(f"run stopped early ({engine.aborted}); partial results kept")
        skipped = sum(1 for m in models if m.get("detail_status") == "skipped_run_stopped")
        if engine.reviews_incomplete:
            warnings.append(
                f"{engine.reviews_incomplete} product(s) have fewer extracted reviews than Alibaba reports; "
                "see review_summary.coverage_percent / incomplete_reason (product reviews) and "
                "review_summary.store_reviews (supplier feedback)"
            )
        if skipped:
            warnings.append(f"{skipped} product(s) kept with search-card data only "
                            "(detail page not visited after the run stopped)")
        return ScrapeResult(
            raw_products=kept,
            warnings=warnings,
            run_meta=self._run_meta(request, options, engine, models, kept, reject_counts),
        )

    def _run_meta(
        self, request: ScrapeJobRequest, options: AlibabaOptions,
        engine: AlibabaEngine, models: list, kept: list,
        reject_counts: dict[str, int] | None = None,
    ) -> dict:
        opts = request.scraping_options
        filters = request.filters
        supplier_type_requested = options.supplier_type is not SupplierType.all
        price_requested = filters.min_price is not None or filters.max_price is not None
        detail_status: dict[str, int] = {}
        for m in models:
            s = m.get("detail_status") or "not_requested"
            detail_status[s] = detail_status.get(s, 0) + 1
        return {
            "requested": {
                "marketplace": mapper.MARKETPLACE,
                "search_text": engine.cfg.search_text,
                "max_products": opts.max_products,
                "max_pages": opts.max_pages,
                "sort_by": opts.sort_by.value,
                "date_range": opts.date_range.type.value,
                "currency": filters.currency,
                "min_price": float(filters.min_price) if filters.min_price is not None else None,
                "max_price": float(filters.max_price) if filters.max_price is not None else None,
                "exclude_keywords": filters.exclude_keywords,
                "supplier_country": options.supplier_country,
                "supplier_type": options.supplier_type.value,
                "verified_supplier_only": options.verified_supplier_only,
                "trade_assurance_only": options.trade_assurance_only,
                "min_order_quantity": options.min_order_quantity,
                "max_order_quantity": options.max_order_quantity,
                "include_sponsored": options.include_sponsored,
                "verified_reviews_only": options.verified_reviews_only,
            },
            "actual": {
                "products_discovered": len(models),
                "products_kept": len(kept),
                "search_pages_processed": engine.pages_processed,
                "product_failures": engine.failures,
                "search_cards_skipped": engine.skipped,
                "rejected_by_filters_during_crawl": engine.rejected_by_filters,
                "rejected_by_reason": reject_counts or {},
                "detail_pages": detail_status,
                "stopped_early_reason": engine.aborted,
                "review_pages_per_source": "all",
                "product_reviews_available": sum((m.get("review_summary") or {}).get("reviews_available") or 0
                                                 for m in kept),
                "product_reviews_extracted": sum((m.get("review_summary") or {}).get("reviews_extracted") or 0
                                                 for m in kept),
                "products_reviews_incomplete": engine.reviews_incomplete,
            },
            "filters_applied": {
                "price_range": "applied_at_source_and_verified_on_product_page"
                if price_requested else "not_requested",
                "exclude_keywords": "applied_on_search_title" if filters.exclude_keywords else "not_requested",
                "verified_supplier_only": "applied" if options.verified_supplier_only else "not_requested",
                "trade_assurance_only": "applied_at_source_and_verified_on_product_page"
                if options.trade_assurance_only else "not_requested",
                "supplier_country": "applied" if options.supplier_country else "not_requested",
                "supplier_type": "applied" if supplier_type_requested else "not_requested",
                "min_order_quantity": "applied_at_source" if options.min_order_quantity else "not_requested",
                "max_order_quantity": "applied" if options.max_order_quantity else "not_requested",
                "include_sponsored": "included" if options.include_sponsored else "sponsored_excluded",
                "verified_reviews_only": "applied" if options.verified_reviews_only else "not_requested",
                "date_range": "applied_on_review_date",
            },
            "notes": {
                "currency": "prices recorded in the currency Alibaba displays; Alibaba's own USD "
                            "figures are kept alongside; no conversion performed",
                "price_range": "a product is kept when its price range overlaps the requested range, "
                               "compared in filters.currency (display currency, or Alibaba's USD figure "
                               "when filters.currency is USD); products whose price cannot be compared "
                               "are kept",
                "date_range": "reviews without a parseable date are kept",
                "reviews": "product reviews and supplier (store) feedback are both embedded in "
                           "'reviews', told apart by review_type",
                "supplier_signals": "supplier country/type/verification are used for filtering and "
                                    "stored on entities.retailer as seller fields",
            },
        }

    def to_records(
        self, result: ScrapeResult, request: ScrapeJobRequest, run_id: str
    ) -> list[SocialMentionRecord]:
        records: list[SocialMentionRecord] = []
        for model in result.raw_products:
            records.extend(mapper.build_records(model, request, run_id))
        return records

    def _engine_config(
        self, request: ScrapeJobRequest, options: AlibabaOptions,
        reject_counts: dict[str, int] | None = None, run_id: str = "",
    ) -> EngineConfig:
        search = request.search
        terms = [search.product]
        if search.brand:
            terms.append(search.brand)
        terms.extend(search.keywords)
        search_text = " ".join(t for t in terms if t).strip()

        filters = request.filters
        opts = request.scraping_options
        return EngineConfig(
            job_id=run_id,
            search_text=search_text,
            sort_by=opts.sort_by.value,
            filter_verified=options.verified_supplier_only,
            filter_trade_assurance=options.trade_assurance_only,
            min_price=float(filters.min_price) if filters.min_price is not None else None,
            max_price=float(filters.max_price) if filters.max_price is not None else None,
            min_quantity=options.min_order_quantity,
            include_sponsored=options.include_sponsored,
            exclude_keywords=filters.exclude_keywords,
            max_pages=opts.max_pages,
            max_products=opts.max_products,
            fetch_reviews=True,
            review_concurrency=settings.review_concurrency,
            feedback_concurrency=settings.feedback_concurrency,
            verified_reviews_only=options.verified_reviews_only,
            max_retries=settings.alibaba_max_retries,
            min_delay_seconds=settings.alibaba_min_delay_seconds,
            max_delay_seconds=settings.alibaba_max_delay_seconds,
            headless=settings.browser_headless,
            browser_channel=settings.browser_channel,
            chrome_profile_dir=settings.profile_for("alibaba"),
            nav_timeout_ms=settings.nav_timeout_ms,
            captcha_wait_seconds=settings.captcha_wait_seconds,
            debug_dir=settings.debug_dir,
            # Filter during the crawl so max_products counts only kept products --
            # Alibaba ignores URL refinements, so raw search cards are often off-filter.
            accept=self._accept_logged(request, options, reject_counts),
        )

    @staticmethod
    def _price_bounds(model: dict, currency: str | None) -> tuple[float, float] | None:
        """(min, max) product price in ``currency`` as the page shows it; None
        when it cannot be compared without converting."""
        price = resolve_price((model.get("product_details") or {}).get("price_range"), model.get("product_ex"))
        wanted = currency.strip().upper() if currency else None
        if price["price_min"] is not None and (wanted is None or price.get("currency") == wanted):
            return float(price["price_min"]), float(price["price_max"] if price["price_max"] is not None
                                                    else price["price_min"])
        if wanted == "USD" and price.get("usd_min") is not None:
            return float(price["usd_min"]), float(price.get("usd_max") or price["usd_min"])
        return None

    def _passes_filters(
        self, model: dict, request: ScrapeJobRequest, options: AlibabaOptions
    ) -> bool:
        return self._reject_reason(model, request, options) is None

    def _accept_logged(self, request: ScrapeJobRequest, options: AlibabaOptions,
                       reject_counts: dict[str, int] | None = None):
        """Filter for the engine that also logs WHY a product was dropped, so
        an empty run can be diagnosed from the worker log."""
        def accept(model: dict) -> bool:
            reason = self._reject_reason(model, request, options)
            if reason is not None:
                pd = model.get("product_details") or {}
                _log.info("event=filter_reject product_id=%s reason=%s detail=%s",
                          pd.get("product_id"), reason, self._reason_detail(model, reason, request))
            if reason is not None and reject_counts is not None:
                reject_counts[reason] = reject_counts.get(reason, 0) + 1
            return reason is None
        return accept

    def _reason_detail(self, model: dict, reason: str, request: ScrapeJobRequest):
        if reason.startswith("price"):
            return self._price_bounds(model, request.filters.currency)
        seller = model.get("seller_native") or {}
        supplier = model.get("supplier_details") or {}
        return {"verification": supplier.get("verification_status"),
                "country": seller.get("companyRegisterCountry") or supplier.get("country"),
                "business_type": seller.get("companyBusinessType")}

    def _reject_reason(
        self, model: dict, request: ScrapeJobRequest, options: AlibabaOptions
    ) -> str | None:
        seller = model.get("seller_native") or {}
        supplier = model.get("supplier_details") or {}
        f = request.filters

        # The price refinement is also sent to Alibaba; re-check against the
        # product's own price because search refinements can admit off-range
        # offers (as Amazon). Ranges must overlap; uncomparable prices are kept.
        if f.min_price is not None or f.max_price is not None:
            bounds = self._price_bounds(model, f.currency)
            if bounds is not None:
                lo, hi = bounds
                if f.max_price is not None and lo > float(f.max_price):
                    return "price_above_max"
                if f.min_price is not None and hi < float(f.min_price):
                    return "price_below_min"

        if options.verified_supplier_only:
            if supplier.get("verification_status") != "Verified":
                return "not_verified_supplier"

        # Applied at source; drop only on explicit evidence from the product
        # page that the supplier does not offer Trade Assurance.
        if options.trade_assurance_only and seller.get("tradeAssurance") is False:
            return "no_trade_assurance"

        if options.supplier_country:
            raw_country = seller.get("companyRegisterCountry") or supplier.get("country")
            country = country_code(raw_country)
            wanted = {country_code(c) for c in options.supplier_country} - {None}
            if country is None or country not in wanted:
                return "supplier_country"

        if options.supplier_type is not SupplierType.all:
            business_type = (seller.get("companyBusinessType") or "").lower()
            needle = "manufacturer" if options.supplier_type is SupplierType.manufacturer else "trading"
            if needle not in business_type:
                return "supplier_type"

        if options.max_order_quantity is not None:
            ex = model.get("product_ex") or {}
            moq_value = ex.get("moq_value")
            if moq_value is None:
                moq_value = parse_moq(model["product_details"].get("moq")).get("moq_value")
            if moq_value is not None and moq_value > options.max_order_quantity:
                return "moq_above_max"

        # Alibaba nests the title under product_details, unlike other platforms'
        # flat product_name -- read the nested field, or model matching silently
        # breaks for any search containing a digit (e.g. "iPhone 15").
        product_name = (model.get("product_details") or {}).get("product_name")
        if not matches_requested_model(product_name, request.search):
            return "different_model"
        if is_accessory_listing(product_name, request.search):
            return "accessory_listing"

        return None
