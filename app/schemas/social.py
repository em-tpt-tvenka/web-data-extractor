"""Request format for social-media scraping (POST /api/v1/social/jobs).

    {
      "platform": "instagram",
      "search":  {"product", "brand", "category", "keywords", "country", "language"},
      "filters": {"date_range", "content_types", "sentiment", "max_records"},
      "extraction_options": {include_product_urls, include_images, include_videos,
                             include_engagement, include_comments, include_product_specs,
                             perform_sentiment_analysis, detect_influencers, remove_duplicates},
      "storage": {"mongodb", "csv", "json"}
    }

Empty strings, empty lists and nulls mean "use the default", so the blank
template is valid except for the two required values: ``platform`` and
``search.product``. The request is translated into the internal
``ScrapeJobRequest`` so the existing job pipeline runs it unchanged.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.scraping import DateRangeType, ScrapeJobRequest, StorageOptions

# Social platforms the request format knows about. Only those with a scraper
# are accepted for jobs; the others get a clear "not implemented yet" answer.
SOCIAL_PLATFORMS = {
    "instagram": "instagram.com",
    "facebook": "facebook.com",
    "youtube": "youtube.com",
    "x": "x.com",
    "twitter": "x.com",
    "tiktok": "tiktok.com",
    "linkedin": "linkedin.com",
    "reddit": "reddit.com",
}
IMPLEMENTED_SOCIAL_PLATFORMS = {"instagram"}


class ContentType(str, Enum):
    advertisements = "advertisements"
    public_posts = "public_posts"
    influencer_reviews = "influencer_reviews"
    customer_feedback = "customer_feedback"
    videos = "videos"


class SentimentLabel(str, Enum):
    positive = "positive"
    negative = "negative"
    neutral = "neutral"
    mixed = "mixed"


def _blank_to_none(value):
    if isinstance(value, str) and not value.strip():
        return None
    return value


class _Lenient(BaseModel):
    """Treat "" as missing for every string field."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _blanks(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {k: _blank_to_none(v) for k, v in data.items()}
        return data


class SocialSearch(_Lenient):
    product: str = Field(min_length=1, description="What to look for, e.g. 'Vivo smartphones'. Required.")
    brand: str | None = None
    category: str | None = Field(default=None, description="e.g. Mobiles, Smartphones, TV, Laptops, Tablets")
    keywords: list[str] = Field(default_factory=list)
    country: str | None = Field(default=None, description="ISO country code, e.g. IN (recorded on each record)")
    language: str | None = None

    @field_validator("product", mode="before")
    @classmethod
    def _product_required(cls, value):
        if value is None or (isinstance(value, str) and not value.strip()):
            raise ValueError("search.product is required, e.g. 'Vivo smartphones'")
        return value

    @field_validator("keywords", mode="before")
    @classmethod
    def _keywords(cls, value):
        return [k.strip() for k in (value or []) if isinstance(k, str) and k.strip()]

    @field_validator("country")
    @classmethod
    def _country(cls, value: str | None) -> str | None:
        if value is None:
            return None
        v = value.strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", v):
            raise ValueError("country must be a 2-letter ISO code such as 'IN'")
        return v


class SocialFilters(_Lenient):
    date_range: DateRangeType | None = Field(
        default=None, description="monthly | quarterly | last_1_year | last_2_years (default last_1_year)")
    content_types: list[ContentType] = Field(
        default_factory=list, description="Empty = all types. advertisements, public_posts, "
                                          "influencer_reviews, customer_feedback, videos")
    sentiment: list[SentimentLabel] = Field(
        default_factory=list, description="Keep only posts with these sentiments. Empty or all four = no filter.")
    max_records: int | None = Field(default=None, ge=0, le=500, description="Posts to collect (default 20; 0 = unlimited)")

    @field_validator("date_range", mode="before")
    @classmethod
    def _no_custom(cls, value):
        if value == "custom":
            raise ValueError("custom date ranges are not supported here; use monthly, quarterly, "
                             "last_1_year or last_2_years")
        return value

    @field_validator("content_types", "sentiment", mode="before")
    @classmethod
    def _lists(cls, value):
        return [v for v in (value or []) if not (isinstance(v, str) and not v.strip())]


class ExtractionOptions(BaseModel):
    """null = default (true)."""

    model_config = ConfigDict(extra="forbid")

    include_product_urls: bool | None = None
    include_images: bool | None = None
    include_videos: bool | None = None
    include_engagement: bool | None = None
    include_comments: bool | None = None
    include_product_specs: bool | None = None
    perform_sentiment_analysis: bool | None = None
    detect_influencers: bool | None = None
    remove_duplicates: bool | None = None
    transcribe_videos: bool | None = None

    def resolved(self) -> dict[str, bool]:
        return {k: (True if v is None else bool(v)) for k, v in self.model_dump().items()}


class SocialScrapeRequest(_Lenient):
    platform: str = Field(description="Social platform, e.g. 'instagram'. Required.")
    search: SocialSearch
    filters: SocialFilters = Field(default_factory=SocialFilters)
    extraction_options: ExtractionOptions = Field(default_factory=ExtractionOptions)
    storage: StorageOptions = Field(default_factory=StorageOptions)

    @field_validator("platform", mode="before")
    @classmethod
    def _platform(cls, value):
        v = (value or "").strip().lower() if isinstance(value, str) else value
        if not v:
            raise ValueError("platform is required, e.g. 'instagram'")
        if v not in SOCIAL_PLATFORMS:
            raise ValueError(f"unknown social platform {value!r}; known: {sorted(SOCIAL_PLATFORMS)}")
        return v

    def to_scrape_request(self) -> ScrapeJobRequest:
        """The internal job request the orchestrator runs."""
        s, f = self.search, self.filters
        flags = self.extraction_options.resolved()
        max_records = 20 if f.max_records is None else f.max_records
        platform_options = {
            "category": map_category(s.category, s.product),
            "include_product_urls": flags["include_product_urls"],
            "include_images": flags["include_images"],
            "include_videos": flags["include_videos"],
            "include_engagement": flags["include_engagement"],
            "include_comments": flags["include_comments"],
            "include_product_specs": flags["include_product_specs"],
            "perform_sentiment_analysis": flags["perform_sentiment_analysis"],
            "detect_influencer": flags["detect_influencers"],
            "remove_duplicates": flags["remove_duplicates"],
            "transcribe_videos": flags["transcribe_videos"],
            "content_types": [c.value for c in f.content_types],
            "sentiment_filter": [x.value for x in f.sentiment],
            "country": s.country,
        }
        return ScrapeJobRequest.model_validate({
            "platform": self.platform,
            "search": {
                "product": s.product, "brand": s.brand, "keywords": s.keywords,
                "marketplace": SOCIAL_PLATFORMS[self.platform], "language": s.language,
            },
            "filters": {},
            "scraping_options": {
                "max_products": max_records,
                # scroll rounds per hashtag: enough to surface ~4x the wanted posts
                "max_pages": min(10, max(1, -(-max_records // 6))),
                "sort_by": "relevance",
                "date_range": {"type": (f.date_range or DateRangeType.last_1_year).value},
            },
            "platform_options": {self.platform: platform_options},
            "storage": self.storage.model_dump(by_alias=True),
        })


_CATEGORY_MAP = {
    "smartphones": ("mobile", "mobiles", "phone", "phones", "smartphone", "smartphones", "cell phone"),
    "tv": ("tv", "tvs", "television", "televisions", "smart tv", "smart tvs"),
    "laptops": ("laptop", "laptops", "notebook", "notebooks", "computer", "computers"),
    "tablets": ("tablet", "tablets", "ipad"),
    "wearables": ("wearable", "wearables", "smartwatch", "smartwatches", "watch", "watches", "fitness band"),
    "audio": ("audio", "headphones", "earbuds", "earphones", "speakers", "soundbar"),
    "cameras": ("camera", "cameras"),
    "gaming": ("gaming", "console", "consoles"),
}


def map_category(category: str | None, product: str | None = None) -> str:
    """'Mobiles' -> 'smartphones', 'Televisions' -> 'tv' ...; 'auto' when unknown."""
    for text in (category, product):
        t = (text or "").strip().lower()
        if not t:
            continue
        for cat, words in _CATEGORY_MAP.items():
            if t in words or any(re.search(rf"\b{re.escape(w)}\b", t) for w in words):
                return cat
    return "auto"


SOCIAL_REQUEST_EXAMPLE = {
    "platform": "instagram",
    "search": {
        "product": "Vivo smartphones",
        "brand": "Vivo",
        "category": "Mobiles",
        "keywords": ["Vivo 5G", "Vivo camera", "Vivo smartphone review", "Vivo smartphone price"],
        "country": "IN",
        "language": "en",
    },
    "filters": {
        "date_range": "last_1_year",
        "content_types": ["advertisements", "public_posts", "influencer_reviews",
                          "customer_feedback", "videos"],
        "sentiment": ["positive", "negative", "neutral", "mixed"],
        "max_records": 100,
    },
    "extraction_options": {
        "include_product_urls": True,
        "include_images": True,
        "include_videos": True,
        "include_engagement": True,
        "include_comments": True,
        "include_product_specs": True,
        "perform_sentiment_analysis": True,
        "detect_influencers": True,
        "remove_duplicates": True,
    },
    "storage": {"mongodb": False, "csv": True, "json": True},
}

SOCIAL_REQUEST_TEMPLATE = {
    "platform": "",
    "search": {"product": "", "brand": "", "category": "", "keywords": [], "country": "", "language": ""},
    "filters": {"date_range": "", "content_types": [], "sentiment": [], "max_records": None},
    "extraction_options": {k: None for k in ExtractionOptions.model_fields},
    "storage": {"mongodb": None, "csv": None, "json": None},
}
