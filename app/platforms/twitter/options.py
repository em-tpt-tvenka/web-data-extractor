from __future__ import annotations

import re
from enum import Enum

from pydantic import BaseModel, Field, field_validator

from app.schemas.config_schema import (
    ConfigField,
    FieldOption,
    FieldType,
    PlatformConfigSchema,
    ValidationRule,
)

SUPPORTED_MARKETPLACES = {"x.com", "twitter.com"}


def resolve_marketplace(value: str | None) -> str:
    """Normalize Twitter/X marketplace ('x.com', 'twitter.com', '' -> 'x.com')."""
    raw = (value or "").strip()
    if not raw:
        return "x.com"
    domain = re.sub(r"^(https?://)?(www\.)?", "", raw.lower()).split("/")[0]
    if domain not in SUPPORTED_MARKETPLACES:
        raise ValueError(
            f"unsupported Twitter marketplace {value!r}; use one of {sorted(SUPPORTED_MARKETPLACES)}"
        )
    return domain


def normalize_handle(value: str) -> str:
    """Normalize '@handle' or 'https://x.com/handle' to bare lowercase handle."""
    s = (value or "").strip()
    s = re.sub(r"^https?://(www\.)?(x\.com|twitter\.com)/", "", s, flags=re.I)
    s = s.split("/")[0].split("?")[0].lstrip("@").strip()
    return s


class TwitterSearchTab(str, Enum):
    auto = "auto"
    top = "top"
    latest = "latest"
    media = "media"


class TwitterOptions(BaseModel):
    include_product_urls: bool = True
    include_images: bool = True
    include_videos: bool = True
    include_engagement: bool = True
    include_comments: bool = True
    include_product_specs: bool = True
    perform_sentiment_analysis: bool = True
    detect_influencer: bool = True
    remove_duplicates: bool = True

    scrape_account_details: bool = True
    target_accounts: list[str] = Field(default_factory=list)
    max_comments_per_post: int = Field(default=20, ge=0, le=200)
    electronics_only: bool = True
    require_price: bool = False
    influencer_min_followers: int = Field(default=10_000, ge=0)
    search_tab: TwitterSearchTab = TwitterSearchTab.auto

    model_config = {"extra": "forbid"}

    @field_validator("target_accounts")
    @classmethod
    def _clean_handles(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for item in value or []:
            handle = normalize_handle(item)
            if handle and handle.lower() not in seen:
                seen.add(handle.lower())
                out.append(handle)
        return out


def config_schema() -> PlatformConfigSchema:
    fields = [
        ConfigField(
            name="include_product_urls",
            label="Include product URLs",
            type=FieldType.boolean,
            default=True,
            description="Extract and attach product/retailer URLs mentioned in posts and cards.",
        ),
        ConfigField(
            name="include_images",
            label="Include images",
            type=FieldType.boolean,
            default=True,
            description="Collect image URLs attached to posts, product cards, and profiles.",
        ),
        ConfigField(
            name="include_videos",
            label="Include videos",
            type=FieldType.boolean,
            default=True,
            description="Collect video/GIF media URLs and thumbnails from posts.",
        ),
        ConfigField(
            name="include_engagement",
            label="Include engagement metrics",
            type=FieldType.boolean,
            default=True,
            description="Collect likes, reposts/retweets, replies, views, and bookmarks.",
        ),
        ConfigField(
            name="include_comments",
            label="Include comments/replies",
            type=FieldType.boolean,
            default=True,
            description="Collect replies/comments on each post as embedded review/comment records.",
        ),
        ConfigField(
            name="include_product_specs",
            label="Include product specifications",
            type=FieldType.boolean,
            default=True,
            description="Extract electronics specifications (RAM, storage, display, chipset, battery, camera) from post text.",
        ),
        ConfigField(
            name="perform_sentiment_analysis",
            label="Perform sentiment analysis",
            type=FieldType.boolean,
            default=True,
            description="Classify sentiment (positive/negative/neutral/mixed), aspects, and complaints for posts and comments.",
        ),
        ConfigField(
            name="detect_influencer",
            label="Detect influencers",
            type=FieldType.boolean,
            default=True,
            description="Identify tech influencers/creators and account tier based on followers, verification, and bio signals.",
        ),
        ConfigField(
            name="remove_duplicates",
            label="Remove duplicates",
            type=FieldType.boolean,
            default=True,
            description="Deduplicate identical or near-duplicate posts/reposts by tweet ID and normalized content hash.",
        ),
        ConfigField(
            name="scrape_account_details",
            label="Scrape full account page details",
            type=FieldType.boolean,
            default=True,
            description="Visit/capture full Twitter account profile details (bio, followers, following, posts count, verified badge, location, website, joined date).",
        ),
        ConfigField(
            name="target_accounts",
            label="Target Twitter accounts",
            type=FieldType.array,
            item_type=FieldType.string,
            default=[],
            description="Optional list of @handles or profile URLs to scrape directly alongside search.",
        ),
        ConfigField(
            name="max_comments_per_post",
            label="Max comments per post",
            type=FieldType.integer,
            default=20,
            description="Maximum replies/comments collected per tweet when include_comments is enabled.",
            validation=ValidationRule(minimum=0, maximum=200),
        ),
        ConfigField(
            name="electronics_only",
            label="Electronics products only",
            type=FieldType.boolean,
            default=True,
            description="Filter results to electronics-related content (smartphones, TVs, laptops, audio, wearables, etc.).",
        ),
        ConfigField(
            name="require_price",
            label="Require price when filtering by price",
            type=FieldType.boolean,
            default=False,
            description="When true and min_price/max_price are set, exclude posts without a parseable price.",
        ),
        ConfigField(
            name="influencer_min_followers",
            label="Influencer minimum followers",
            type=FieldType.integer,
            default=10_000,
            description="Minimum follower count threshold for classifying an author as an influencer.",
            validation=ValidationRule(minimum=0),
        ),
        ConfigField(
            name="search_tab",
            label="Search tab",
            type=FieldType.enum,
            default=TwitterSearchTab.auto.value,
            description="Twitter search tab ('auto' derives from scraping_options.sort_by).",
            options=[
                FieldOption(value=TwitterSearchTab.auto.value, label="Auto (from sort_by)"),
                FieldOption(value=TwitterSearchTab.top.value, label="Top"),
                FieldOption(value=TwitterSearchTab.latest.value, label="Latest"),
                FieldOption(value=TwitterSearchTab.media.value, label="Media"),
            ],
        ),
    ]
    return PlatformConfigSchema(platform="twitter", fields=fields)
