from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

class Platform(str, Enum):
    alibaba = "alibaba"
    amazon = "amazon"
    flipkart = "flipkart"
    samsung = "samsung"
    bestbuy = "bestbuy"
    walmart = "walmart"
    youtube = "youtube"
    instagram = "instagram"
    twitter = "twitter"
    google_news = "google_news"

class SortBy(str, Enum):
    relevance = "relevance"
    price_asc = "price_asc"
    price_desc = "price_desc"
    rating = "rating"
    newest = "newest"

class DateRangeType(str, Enum):
    monthly = "monthly"
    quarterly = "quarterly"
    last_1_year = "last_1_year"
    last_2_years = "last_2_years"
    custom = "custom"

class DateRange(BaseModel):
    type: DateRangeType = DateRangeType.last_1_year
    start_date: date | None = None
    end_date: date | None = None
    date_field: str | None = None

    @model_validator(mode="after")
    def _check_custom(self) -> DateRange:
        if self.type is DateRangeType.custom:
            if self.start_date is None or self.end_date is None:
                raise ValueError("custom date_range requires both start_date and end_date")
            if self.start_date > self.end_date:
                raise ValueError("start_date cannot be after end_date")
        return self

class SearchParams(BaseModel):
    # Required for every platform except google_news (enforced below in
    # ScrapeJobRequest._validate_marketplace_for_platform, not here) -- the
    # News Intelligence module supports arbitrary search modes (brand-only,
    # category-only, keywords-only) where no single "product" exists.
    product: str | None = Field(default=None, min_length=1)
    category: str | None = None
    brand: str | None = None
    keywords: list[str] = Field(default_factory=list)
    # Named rivals to generate competitor-activity queries against (news
    # search only today; harmless no-op default for every other platform).
    competitors: list[str] = Field(default_factory=list)
    marketplace: str = Field(default="")
    language: str | None = None

class CommonFilters(BaseModel):
    min_price: Decimal | None = Field(default=None, ge=0)
    max_price: Decimal | None = Field(default=None, ge=0)
    currency: str | None = None
    exclude_keywords: list[str] = Field(default_factory=list)
    min_relevance_score: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def _price_order(self) -> CommonFilters:
        if (
            self.min_price is not None
            and self.max_price is not None
            and self.min_price > self.max_price
        ):
            raise ValueError("min_price cannot be greater than max_price")
        return self

class ScrapingOptions(BaseModel):
    max_products: int = Field(default=20, ge=0, le=500)  # 0 = unlimited (collect everything the search returns)
    max_pages: int = Field(default=1, ge=0, le=50)
    sort_by: SortBy = SortBy.relevance
    date_range: DateRange = Field(default_factory=DateRange)
    include_youtube: bool | None = Field(
        default=None,
        description=(
            "Whether to fetch related YouTube videos, likes, and comments after scraping "
            "products from an e-commerce platform. Defaults to settings.youtube_enrichment_enabled."
        ),
    )
    include_reviews: bool | None = None
    include_comments: bool | None = None
    include_author_profiles: bool | None = None
    include_commenter_profiles: bool | None = None
    include_influencer_details: bool | None = None
    include_engagement_metrics: bool | None = None
    include_sentiment_analysis: bool | None = None
    max_comments_per_post: int | None = Field(default=None, ge=0, le=5000)


class OutputOptions(BaseModel):
    formats: list[Literal["json", "csv", "excel"]] = Field(
        default_factory=lambda: ["json", "csv"]
    )
    include_scraping_timestamp: bool = True
    preserve_search_result_order: bool = True
    remove_duplicate_posts: bool = True

class TrackingOptions(BaseModel):
    save_history: bool = True
    track_price_changes: bool = True
    track_availability_changes: bool = True
    track_rating_changes: bool = True
    track_review_changes: bool = True
    track_seller_changes: bool = True
    track_specification_changes: bool = True

DEFAULT_TRACKING = TrackingOptions()

class StorageOptions(BaseModel):
    """Where one job's results go. null = the service default
    (settings.use_mongodb / export_json; csv off). Excel follows export_excel."""

    model_config = {"extra": "forbid", "populate_by_name": True}

    mongodb: bool | None = None
    csv: bool | None = None
    # "json" in requests; renamed in Python because BaseModel.json() exists.
    json_file: bool | None = Field(default=None, alias="json")

_REQUEST_EXAMPLE = {
    "platform": "alibaba",
    "search": {
        "product": "stainless steel water bottle",
        "brand": "",
        "keywords": ["insulated", "750ml"],
        "marketplace": "alibaba.com",
        "language": "en",
    },
    "filters": {
        "min_price": 1,
        "max_price": 20,
        "currency": "USD",
        "exclude_keywords": ["sample", "used"],
    },
    "scraping_options": {
        "max_products": 20,
        "max_pages": 1,
        "sort_by": "relevance",
        "date_range": {"type": "last_1_year", "start_date": None, "end_date": None},
    },
    "platform_options": {
        "alibaba": {
            "verified_supplier_only": True,
            "trade_assurance_only": False,
            "supplier_country": ["CN"],
            "supplier_type": "manufacturer",
            "include_sponsored": False,
        }
    },
}


_AMAZON_REQUEST_EXAMPLE = {
    "platform": "amazon",
    "search": {
        "product": "refrigerator",
        "brand": "",
        "keywords": ["double door"],
        "marketplace": "amazon.in",
        "language": "en",
    },
    "filters": {
        "min_price": 15000,
        "max_price": 60000,
        "currency": "INR",
        "exclude_keywords": ["cover", "stand"],
    },
    "scraping_options": {
        "max_products": 5,
        "max_pages": 1,
        "sort_by": "relevance",
        "date_range": {"type": "last_1_year", "start_date": None, "end_date": None},
    },
    "platform_options": {
        "amazon": {
            "include_sponsored": False,
            "fulfilled_by_amazon_only": False,
            "review_sort": "recent",
            "verified_reviews_only": False,
        }
    },
}



_INSTAGRAM_REQUEST_EXAMPLE = {
    "platform": "instagram",
    "search": {
        "product": "iPhone 16",
        "brand": "Apple",
        "keywords": ["smartphone", "unboxing"],
        "marketplace": "instagram.com",
        "language": "en",
    },
    "filters": {"exclude_keywords": ["giveaway", "case", "cover"]},
    "scraping_options": {
        "max_products": 10,
        "max_pages": 2,
        "sort_by": "relevance",
        "date_range": {"type": "last_1_year", "start_date": None, "end_date": None},
    },
    "platform_options": {
        "instagram": {
            "hashtags": ["iphone16"],
            "profiles": [],
            "category": "smartphones",
            "include_product_urls": True,
            "include_images": True,
            "include_videos": True,
            "include_engagement": True,
            "include_comments": True,
            "max_comments_per_post": None,
            "include_product_specs": True,
            "perform_sentiment_analysis": True,
            "detect_influencer": True,
            "influencer_min_followers": 10000,
            "remove_duplicates": True,
            "transcribe_videos": True,
            "transcription_language": None,
        }
    },
}


_TWITTER_REQUEST_EXAMPLE = {
    "platform": "twitter",
    "search": {
        "product": "iQOO Z10x",
        "category": "smartphones",
        "brand": "iQOO",
        "keywords": [
            "iQOO Z10x review",
            "iQOO Z10x battery",
            "iQOO Z10x camera",
            "iQOO Z10x performance",
            "iQOO Z10x complaints",
        ],
        "marketplace": "x.com",
        "language": "en",
    },
    "filters": {
        "exclude_keywords": ["movie review", "film review", "movie trailer", "spam"],
        "min_relevance_score": 0.75,
    },
    "scraping_options": {
        "max_products": 20,
        "max_pages": 3,
        "sort_by": "relevance",
        "date_range": {
            "type": "last_1_year",
            "start_date": None,
            "end_date": None,
            "date_field": "created_at",
        },
        "include_reviews": True,
        "include_comments": True,
        "include_author_profiles": True,
        "include_commenter_profiles": False,
        "include_influencer_details": True,
        "include_engagement_metrics": True,
        "include_sentiment_analysis": True,
        "max_comments_per_post": 200,
    },
    "platform_options": {
        "twitter": {
            "search_type": ["keyword", "hashtag", "product"],
            "review_sort": "recent",
            "include_product_urls": True,
            "include_images": True,
            "include_videos": True,
            "include_engagement": True,
            "include_comments": True,
            "perform_sentiment_analysis": True,
            "detect_influencer": True,
            "remove_duplicates": True,
            "scrape_account_details": True,
            "target_accounts": [],
            "max_comments_per_post": 200,
            "influencer_min_followers": 1_000,
            "collect_tweet_replies": True,
            "collect_commenter_profiles": True,
            "collect_author_followers": True,
            "collect_verified_status": True,
            "influencer_identification": True,
            "filter_unrelated_tweets": True,
            "filter_unrelated_replies": False,
            "calculate_engagement_rate": True,
            "transcribe_videos": True,
            "transcription_language": None,
        }
    },
    "output_options": {
        "formats": ["json", "csv"],
        "include_scraping_timestamp": True,
        "preserve_search_result_order": True,
        "remove_duplicate_posts": True,
    },
}


class ScrapeJobRequest(BaseModel):
    platform: Platform
    search: SearchParams
    filters: CommonFilters = Field(default_factory=CommonFilters)
    scraping_options: ScrapingOptions = Field(default_factory=ScrapingOptions)
    output_options: OutputOptions | None = None
    platform_options: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description=(
            "Per-platform settings, keyed by platform name. Only the entry that "
            "matches `platform` is used; unknown platform keys are rejected. Fetch "
            "the valid keys for a platform from "
            "GET /api/v1/platforms/{platform}/config-schema."
        ),
    )

    storage: StorageOptions | None = Field(
        default=None,
        description="Optional per-job storage choice: {mongodb, csv, json}; omitted = service defaults.",
    )

    @model_validator(mode="after")
    def _validate_marketplace_for_platform(self) -> ScrapeJobRequest:
        mp = (self.search.marketplace or "").strip()
        if self.platform is Platform.twitter:
            if not mp:
                self.search.marketplace = "x.com"
        elif self.platform is Platform.google_news:
            if not mp:
                self.search.marketplace = "news.google.com"
        elif not mp:
            raise ValueError("search.marketplace is required (must be at least 1 character)")

        if self.platform is Platform.google_news:
            # Arbitrary search mode: any one of product/brand/category/keywords
            # is enough to build a query -- never restricted to "product".
            if not (self.search.product or self.search.brand or self.search.category
                    or self.search.keywords):
                raise ValueError(
                    "search: at least one of product, brand, category or keywords "
                    "is required for google_news"
                )
        elif not (self.search.product or "").strip():
            raise ValueError("search.product is required (must be at least 1 character)")
        return self

    @field_validator("platform_options")
    @classmethod
    def _options_for_known_platform(
        cls, value: dict[str, dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        allowed = {p.value for p in Platform}
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f"unknown platform_options keys: {sorted(unknown)}")
        return value

    def options_for_platform(self) -> dict[str, Any]:
        return self.platform_options.get(self.platform.value, {})

class JobStatus(str, Enum):
    pending = "pending"
    queued = "queued"
    running = "running"
    # A CAPTCHA/challenge is paused waiting on a human operator (see
    # app/captcha/). Additive and non-terminal: every exhaustive match over
    # JobStatus elsewhere in the codebase (e.g. JobManager.cancel_job's
    # terminal-status check) must not treat this as finished.
    waiting_for_verification = "waiting_for_verification"
    completed = "completed"
    # Scrape finished (adapter.scrape() returned without raising) but an
    # unresolved CAPTCHA/access-restriction event occurred during the run, or
    # the run produced non-fatal warnings. Terminal, but distinct from a clean
    # `completed` so operators/dashboards can tell "finished degraded" apart
    # from "finished clean". See app/orchestrator/engine.py's _run_job_once.
    completed_with_warnings = "completed_with_warnings"
    # Scrape stopped because access was confirmed restricted (CAPTCHA never
    # cleared, or an explicit HTTP 403/blocked response) and zero products
    # were collected. Terminal -- never silently reported as `completed`.
    access_restricted = "access_restricted"
    # Scrape stopped due to a genuine network-level failure (DNS/TLS/connect
    # refused/etc.), not an access restriction. Terminal.
    network_error = "network_error"
    failed = "failed"
    cancelled = "cancelled"

# Terminal statuses that represent "the job won't run again" for the purposes
# of cancellation checks and the extra mark_status retry budget. Additive --
# every exhaustive match over JobStatus elsewhere must use this set (or be
# audited) rather than hand-rolling its own tuple.
TERMINAL_JOB_STATUSES = frozenset({
    JobStatus.completed,
    JobStatus.completed_with_warnings,
    JobStatus.access_restricted,
    JobStatus.network_error,
    JobStatus.failed,
    JobStatus.cancelled,
})

class JobCreatedResponse(BaseModel):
    job_id: str
    status: JobStatus
    platform: Platform
    created_at: datetime

class JobStatusResponse(BaseModel):
    job_id: str
    status: JobStatus
    platform: Platform
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    products_scraped: int = 0
    records_written: int = 0
    exports: dict[str, str] | None = None
    execution_meta: dict[str, Any] | None = None
    error: str | None = None
    recovery_count: int = 0
