"""Build and persist a ``report_summaries`` document from enriched reviews.

Summary generation is a standalone operation: the resulting document is the sole
input to every downstream report, and a compatible summary is reused rather than
recomputed (keyed on filters + aggregation version + data snapshot signature).
"""

from __future__ import annotations

import hashlib

from app.core import identifiers
from app.core.config import settings
from app.core.logging import get_logger
from app.reporting import AGGREGATION_VERSION
from app.reporting.analytics import (
    aftersales_analytics,
    availability_analytics,
    brand_analytics,
    competitor_analytics,
    complaint_analytics,
    engagement_analytics,
    influencer_analytics,
    kpi_calculator,
    media_voice_analytics,
    outlook_analytics,
    pricing_analytics,
    promotion_analytics,
    risk_detection,
    seller_analytics,
    sentiment_analytics,
    topic_analytics,
    trend_analytics,
    whitespace_analytics,
)
from app.reporting.constants import (
    PRICING_SUMMARY_TYPES,
    SECTION_AFTERSALES,
    SECTION_AVAILABILITY,
    SECTION_CHANNEL_MIX,
    SECTION_ENGAGEMENT_KPIS,
    SECTION_INFLUENCER_VOICE,
    SECTION_MEDIA_VOICE,
    SECTION_OUTLOOK,
    SECTION_PRICE_COMPARISON,
    SECTION_PROMOTION,
    SECTION_SELLER_COMPARISON,
    SECTION_TOPIC,
)
from app.reporting.library import LibraryModule, metric_index_entries, run_module
from app.reporting.repositories.indexes import ensure_reporting_indexes
from app.reporting.repositories.news_repository import NewsRepository
from app.reporting.repositories.summary_repository import SummaryRepository
from app.reporting.schemas.report_metrics import DataCoverage, DataQuality
from app.reporting.schemas.report_request import SummaryFiltersIn
from app.reporting.schemas.report_summary import ReportSummary, SummaryFilters
from app.reporting.services.price_data_service import PriceDataBundle, PriceDataService
from app.reporting.services.report_data_service import DataBundle, ReportDataService
from app.reporting.services.social_data_service import SocialDataBundle, SocialDataService
from app.reporting.utils.evidence_selector import select_evidence
from app.reporting.utils.report_helpers import now_iso

_log = get_logger("reporting.summary")


def _summary_key(filters: SummaryFiltersIn, summary_type: str, snapshot: str) -> str:
    basis = f"{summary_type}|{filters.model_dump_json()}|{AGGREGATION_VERSION}|{snapshot}"
    return "key:" + hashlib.sha256(basis.encode()).hexdigest()[:32]


def _news_signature(mentions: list[dict]) -> str:
    """Lightweight snapshot signature for news_mentions -- no separate
    repository/service split for this single-collection domain, so this
    mirrors DataBundle/SocialDataBundle's snapshot_signature inline instead
    of via a dedicated bundle dataclass."""
    dates = sorted(str(m.get("date") or "") for m in mentions)
    return f"news:{len(mentions)}:{dates[-1] if dates else ''}"


class ReportSummaryService:
    def __init__(self) -> None:
        self.data = ReportDataService()
        self.price_data = PriceDataService()
        self.social_data = SocialDataService()
        self.news = NewsRepository()
        self.repo = SummaryRepository()

    async def get_or_create(
        self, filters: SummaryFiltersIn, summary_type: str, *, allow_reuse: bool = True
    ) -> tuple[ReportSummary, bool]:
        """Return ``(summary, reused)``. Reuses a compatible stored summary when
        ``report_reuse_summaries`` is on and the snapshot matches. ``summary_type``
        in ``PRICING_SUMMARY_TYPES`` routes to the pricing/availability/seller
        domain (products + retailers) instead of the review/sentiment one --
        a parallel pipeline, not a variant of the review path below."""
        await ensure_reporting_indexes()
        is_pricing = summary_type in PRICING_SUMMARY_TYPES
        bundle = await (self.price_data.fetch(filters) if is_pricing else self.data.fetch(filters))
        # Social/news data augment the review-domain summary only -- neither
        # is a separate summary_type, just extra sections on the same report.
        social_bundle = SocialDataBundle() if is_pricing else await self.social_data.fetch(filters)
        news_mentions = [] if is_pricing else await self.news.fetch(filters)
        snapshot = (
            f"{bundle.snapshot_signature}|{social_bundle.snapshot_signature}|"
            f"{_news_signature(news_mentions)}"
        )
        key = _summary_key(filters, summary_type, snapshot)

        if allow_reuse and settings.report_reuse_summaries:
            existing = await self.repo.find_reusable(key, filters.tenant_id, filters.project_id)
            if existing:
                _log.info("event=summary_reused summary_id=%s", existing["_id"])
                return ReportSummary.model_validate(existing), True

        # Catalog entries the data cannot back (report_sections with a
        # config.unsupported_reason), read from the database each time.
        from app.reporting.services.section_catalog_service import SectionCatalogService  # noqa: PLC0415
        unsupported = await SectionCatalogService().unsupported_sections()
        summary = (self._build_pricing(filters, summary_type, bundle, key) if is_pricing
                   else self._build(filters, summary_type, bundle, social_bundle, news_mentions, key,
                                    unsupported))
        await self.repo.save(summary)
        _log.info("event=summary_created summary_id=%s reviews=%d products=%d",
                  summary.id, summary.data_coverage.total_reviews, summary.data_coverage.total_products)
        return summary, False

    async def ensure_module_results(
        self, summary: ReportSummary, filters: SummaryFiltersIn, modules: list[LibraryModule]
    ) -> ReportSummary:
        """Compute the module results (library or user-built modules) that
        the summary does not hold yet, or holds from another version of the
        module, from the same dataset the summary was built from, and store
        them on the summary (results + their metrics in ``metric_index``)."""
        needed = [m for m in {m.module_id: m for m in modules}.values()
                  if (summary.module_results.get(m.module_id) or {}).get("version") != m.version]
        if not needed:
            return summary
        is_pricing = summary.summary_type in PRICING_SUMMARY_TYPES
        records = ((await self.price_data.fetch(filters)).listings if is_pricing
                   else (await self.data.fetch(filters)).reviews)
        ctx = {"summary_type": summary.summary_type, "filters": filters.model_dump()}
        for module in needed:
            module_id = module.module_id
            try:
                result = run_module(module, records, ctx)
            except Exception as exc:  # a module bug must not fail the report
                _log.exception("event=library_module_failed module=%s", module_id)
                result = {"module_id": module_id, "name": module.name,
                          "version": module.version, "status": "error",
                          "reason": f"calculation failed: {exc}", "records_analysed": len(records)}
            summary.module_results[module_id] = result
            summary.metric_index.update(metric_index_entries(result))
            _log.info("event=library_module_computed module=%s status=%s records=%d",
                      module_id, result.get("status"), len(records))
        summary.updated_at = now_iso()
        await self.repo.save(summary)
        return summary

    # ── pricing/availability/seller assembly ────────────────────────────────

    def _build_pricing(
        self, filters: SummaryFiltersIn, summary_type: str, bundle: PriceDataBundle, key: str
    ) -> ReportSummary:
        listings = bundle.listings

        pricing, pricing_idx = pricing_analytics.pricing_summary(listings)
        availability, availability_idx = availability_analytics.availability_summary(listings)
        sellers, seller_idx = seller_analytics.seller_summary(listings)

        metric_index: dict = {}
        for frag in (pricing_idx, availability_idx, seller_idx):
            metric_index.update(frag)

        ungrouped = sum(1 for l in listings if not l["group_key"].startswith("heuristic:")
                        and not l["group_key"].startswith("solo:"))
        notes = []
        if listings and ungrouped < len(listings):
            notes.append(
                f"{len(listings) - ungrouped}/{len(listings)} listings grouped by a "
                "(brand, model_number) heuristic or left as singletons -- "
                "canonical_product_id was not set on them at scrape time."
            )

        coverage = DataCoverage(
            total_products=bundle.product_count,
            platforms=len({l["platform"] for l in listings}),
            brands=len({l["brand"] for l in listings if l.get("brand")}),
            categories=len({l["category"] for l in listings if l.get("category")}),
        )
        quality = DataQuality(notes=notes)

        # Zero listings is "unavailable data" for a whole section (nothing was
        # ever scraped/matched), distinct from e.g. zero complaints on a
        # review report, which is itself a meaningful finding -- so these are
        # marked unsupported (and skipped by insight generation) rather than
        # narrated as a zero.
        unsupported_sections: dict[str, str] = {}
        if not pricing:
            unsupported_sections[SECTION_PRICE_COMPARISON] = "no matched product listings in scope"
        if not availability:
            unsupported_sections[SECTION_AVAILABILITY] = "no availability data in scope"
        if not sellers:
            unsupported_sections[SECTION_SELLER_COMPARISON] = "no seller data in scope"

        dr = filters.date_range
        now = now_iso()
        return ReportSummary(
            _id=identifiers.summary_id(),
            tenant_id=filters.tenant_id,
            project_id=filters.project_id,
            summary_type=summary_type,
            aggregation_version=AGGREGATION_VERSION,
            summary_key=key,
            filters=SummaryFilters(
                tenant_id=filters.tenant_id, project_id=filters.project_id,
                platforms=list(filters.platforms), brands=list(filters.brands),
                categories=list(filters.categories),
                start_date=dr.start.isoformat() if dr and dr.start else None,
                end_date=dr.end.isoformat() if dr and dr.end else None,
            ),
            data_coverage=coverage,
            data_quality=quality,
            pricing_summary=pricing,
            availability_summary=availability,
            seller_summary=sellers,
            metric_index=metric_index,
            unsupported_sections=unsupported_sections,
            source_metadata={
                "source_collections": ["products", "retailers"],
                "aggregation_version": AGGREGATION_VERSION,
                "snapshot": bundle.snapshot_meta,
            },
            created_at=now,
            updated_at=now,
        )

    # ── assembly ────────────────────────────────────────────────────────────

    def _build(
        self, filters: SummaryFiltersIn, summary_type: str,
        bundle: DataBundle, social_bundle: SocialDataBundle,
        news_mentions: list[dict], key: str,
        unsupported: dict[str, str] | None = None,
    ) -> ReportSummary:
        reviews = bundle.reviews
        posts = social_bundle.posts

        coverage = kpi_calculator.data_coverage(reviews, bundle.product_count)
        quality = kpi_calculator.data_quality(reviews)
        sentiment = kpi_calculator.sentiment_summary(reviews)

        brands, brand_idx = brand_analytics.brand_metrics(reviews)
        topics, topic_idx = topic_analytics.topic_summary(reviews)
        complaints, complaint_idx = complaint_analytics.complaint_summary(reviews)
        risks, risk_idx = risk_detection.risk_summary(
            reviews,
            growth_threshold=settings.risk_growth_qoq_threshold,
            negative_share_threshold=settings.risk_negative_share_threshold,
            min_volume=settings.risk_min_volume,
        )
        platforms, platform_idx = sentiment_analytics.platform_summary(reviews)
        product_metrics, product_idx = sentiment_analytics.product_summary(reviews)
        trends, trend_idx = trend_analytics.monthly_trends(reviews)
        comp_insights = competitor_analytics.competitive_insights(brands)

        engagement, engagement_idx = engagement_analytics.engagement_summary(posts)
        channels, channel_idx = engagement_analytics.channel_summary(posts)
        influencer, influencer_idx = influencer_analytics.influencer_summary(posts)
        promotions, promotion_idx = promotion_analytics.promotion_summary(reviews)
        aftersales, aftersales_idx = aftersales_analytics.aftersales_summary(reviews)
        outlook, outlook_idx = outlook_analytics.outlook_summary(
            trends,
            min_points=settings.outlook_min_points,
            window=settings.outlook_window,
            watch_drop_pct=settings.outlook_watch_drop_pct,
            monitor_drop_pct=settings.outlook_monitor_drop_pct,
            escalate_drop_pct=settings.outlook_escalate_drop_pct,
        )
        media, media_idx = media_voice_analytics.media_voice_summary(news_mentions)

        unsupported_sections = dict(unsupported or {})
        # Competitive white space needs exactly one brand in scope to name a
        # "client" vs. "competitors" -- otherwise it can't be inferred, so the
        # section is skipped rather than guessed.
        whitespace: list = []
        whitespace_idx: dict = {}
        if len(filters.brands) == 1:
            whitespace, whitespace_idx = whitespace_analytics.competitive_white_space(
                reviews,
                client_brand=filters.brands[0],
                competitor_sentiment_threshold=settings.whitespace_competitor_sentiment_threshold,
                client_sentiment_threshold=settings.whitespace_client_sentiment_threshold,
                min_volume=settings.whitespace_min_volume,
            )
        else:
            unsupported_sections["competitive_white_space"] = (
                "requires exactly one brand in scope to infer the client brand "
                f"(got {len(filters.brands)})"
            )

        # Zero backing records for a whole domain is "unavailable data" (never
        # scraped/matched for this scope), distinct from e.g. zero complaints
        # on a review report, which is itself a meaningful finding -- these
        # are marked unsupported (and skipped by insight generation) rather
        # than narrated as a zero.
        if not topics:
            unsupported_sections[SECTION_TOPIC] = "no themes detected in the reviews in scope"
        if not posts:
            no_posts = "no social posts (Instagram/Twitter/YouTube) in scope"
            unsupported_sections[SECTION_ENGAGEMENT_KPIS] = no_posts
            unsupported_sections[SECTION_CHANNEL_MIX] = no_posts
            unsupported_sections[SECTION_INFLUENCER_VOICE] = no_posts
        if not promotions:
            unsupported_sections[SECTION_PROMOTION] = "no promotional products observed in scope"
        if not aftersales:
            unsupported_sections[SECTION_AFTERSALES] = (
                "no installation/repair/spares/warranty mentions found in the reviews in scope"
            )
        if not outlook.points:
            unsupported_sections[SECTION_OUTLOOK] = "insufficient trend history to project an outlook"
        if not news_mentions:
            unsupported_sections[SECTION_MEDIA_VOICE] = (
                "no Google News mentions found for the brands/keywords in scope"
            )

        metric_index: dict = {}
        metric_index.update(kpi_calculator.metric_index(coverage, sentiment))
        for frag in (brand_idx, topic_idx, complaint_idx, risk_idx,
                     platform_idx, product_idx, trend_idx,
                     engagement_idx, channel_idx, influencer_idx,
                     promotion_idx, aftersales_idx, whitespace_idx, outlook_idx,
                     media_idx):
            metric_index.update(frag)

        evidence = select_evidence(reviews, settings.report_evidence_per_section)
        dr = filters.date_range
        now = now_iso()

        return ReportSummary(
            _id=identifiers.summary_id(),
            tenant_id=filters.tenant_id,
            project_id=filters.project_id,
            summary_type=summary_type,
            aggregation_version=AGGREGATION_VERSION,
            summary_key=key,
            filters=SummaryFilters(
                tenant_id=filters.tenant_id, project_id=filters.project_id,
                platforms=list(filters.platforms), brands=list(filters.brands),
                categories=list(filters.categories),
                start_date=dr.start.isoformat() if dr and dr.start else None,
                end_date=dr.end.isoformat() if dr and dr.end else None,
            ),
            data_coverage=coverage,
            data_quality=quality,
            sentiment_summary=sentiment,
            brand_metrics=brands,
            topic_summary=topics,
            complaint_summary=complaints,
            risk_summary=risks,
            platform_summary=platforms,
            product_summary=product_metrics,
            monthly_trends=trends,
            competitive_insights=comp_insights,
            engagement_summary=engagement,
            channel_summary=channels,
            influencer_summary=influencer,
            promotion_summary=promotions,
            aftersales_summary=aftersales,
            whitespace_summary=whitespace,
            outlook_summary=outlook,
            media_summary=media,
            metric_index=metric_index,
            evidence=evidence,
            unsupported_sections=unsupported_sections,
            source_metadata={
                "source_collections": [
                    "reviews", "products",
                    "instagram_posts", "twitter_posts", "youtube_videos",
                    "news_mentions",
                ],
                "aggregation_version": AGGREGATION_VERSION,
                "snapshot": bundle.snapshot_meta,
                "social_snapshot": social_bundle.snapshot_meta,
            },
            created_at=now,
            updated_at=now,
        )
