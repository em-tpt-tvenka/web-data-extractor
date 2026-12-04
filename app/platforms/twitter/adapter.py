from __future__ import annotations

from app.core.config import settings
from app.core.periods import resolve_window
from app.platforms.base import PlatformAdapter, ScrapeResult
from app.platforms.twitter import mapper
from app.platforms.twitter.engine import TwitterEngine, TwitterEngineConfig
from app.platforms.twitter.options import (
    TwitterOptions,
    TwitterSearchTab,
    config_schema,
    resolve_marketplace,
)
from app.schemas.config_schema import PlatformConfigSchema
from app.schemas.record import SocialMentionRecord
from app.schemas.scraping import ScrapeJobRequest


class TwitterAdapter(PlatformAdapter):
    name = "twitter"

    def config_schema(self) -> PlatformConfigSchema:
        return config_schema()

    def validate_options(self, raw: dict) -> TwitterOptions:
        return TwitterOptions(**(raw or {}))

    def validate_request(self, request: ScrapeJobRequest) -> None:
        resolve_marketplace(request.search.marketplace)

    async def scrape(
        self, request: ScrapeJobRequest, options: TwitterOptions, run_id: str
    ) -> ScrapeResult:
        search = request.search
        terms = [search.product, search.brand, *search.keywords]
        terms.extend(f"from:{account}" for account in options.target_accounts)
        search_text = " ".join(term.strip() for term in terms if term and term.strip())
        tab = options.search_tab
        if tab is TwitterSearchTab.auto:
            tab = TwitterSearchTab.latest if request.scraping_options.sort_by.value == "newest" else TwitterSearchTab.top
        start_date, end_date = resolve_window(request.scraping_options.date_range)
        engine = TwitterEngine(
            TwitterEngineConfig(
                search_text=search_text,
                max_products=request.scraping_options.max_products,
                max_pages=request.scraping_options.max_pages,
                search_tab=tab.value,
                start_date=start_date,
                end_date=end_date,
                exclude_keywords=request.filters.exclude_keywords,
                include_images=options.include_images,
                include_videos=options.include_videos,
                include_engagement=options.include_engagement,
                include_product_urls=options.include_product_urls,
                remove_duplicates=options.remove_duplicates,
                base_url=settings.twitter_base_url,
                headless=settings.browser_headless,
                browser_channel=settings.browser_channel,
                profile_dir=settings.twitter_profile_dir or settings.profile_for("twitter"),
                nav_timeout_ms=settings.nav_timeout_ms,
                captcha_wait_seconds=settings.captcha_wait_seconds,
            )
        )
        posts = await engine.run()
        unsupported = [
            label for enabled, label in (
                (options.include_comments, "comment/reply collection"),
                (options.include_product_specs, "product-spec extraction"),
                (options.perform_sentiment_analysis, "sentiment analysis"),
                (options.detect_influencer, "influencer detection"),
                (options.scrape_account_details, "full account details"),
            ) if enabled
        ]
        warnings = list(engine.warnings)
        if unsupported:
            warnings.append(
                "These requested Twitter options are not implemented yet: "
                + ", ".join(unsupported)
                + "."
            )
        if (
            options.require_price
            or request.filters.min_price is not None
            or request.filters.max_price is not None
        ):
            warnings.append("Price-based filtering is not implemented for Twitter posts yet.")
        return ScrapeResult(
            raw_products=posts,
            warnings=warnings,
            run_meta={
                "requested": {
                    "search_text": search_text,
                    "search_tab": tab.value,
                    "max_products": request.scraping_options.max_products,
                    "max_pages": request.scraping_options.max_pages,
                    "date_range": request.scraping_options.date_range.type.value,
                },
                "actual": {"posts_collected": len(posts)},
                "warnings": warnings,
            },
        )

    def to_records(
        self, result: ScrapeResult, request: ScrapeJobRequest, run_id: str
    ) -> list[SocialMentionRecord]:
        return mapper.build_records(result.raw_products, request, run_id)
