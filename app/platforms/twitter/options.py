from __future__ import annotations
import re
from enum import Enum
from typing import Literal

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
    max_comments_per_post: int = Field(default=200, ge=0, le=5000)
    electronics_only: bool = True
    require_price: bool = False
    influencer_min_followers: int = Field(default=1_000, ge=0)
    search_tab: TwitterSearchTab = TwitterSearchTab.auto
    search_type: list[Literal["keyword", "hashtag", "product"]] = Field(
        default_factory=lambda: ["keyword", "product"]
    )
    review_sort: Literal["recent", "relevance"] | None = None
    collect_tweet_replies: bool | None = None
    collect_commenter_profiles: bool = True
    collect_author_followers: bool = True
    collect_verified_status: bool = True
    influencer_identification: bool | None = None
    filter_unrelated_tweets: bool = True
    filter_unrelated_replies: bool = False
    calculate_engagement_rate: bool = True
    product_aliases: list[str] = Field(default_factory=list)
    synonyms: list[str] = Field(default_factory=list)
    industry: str | None = None
    include_quote_tweets: bool = False
    transcribe_videos: bool = True
    transcription_language: str | None = None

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
            description="Collect public replies on each accepted post as reviews; replies are never searched as posts.",
        ),
        ConfigField(
            name="collect_tweet_replies",
            label="Collect tweet replies",
            type=FieldType.boolean,
            default=None,
            description="Compatibility alias for include_comments; when set, this value takes precedence.",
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
            description="Check post authors' follower counts and identify accounts above the configured influencer threshold.",
        ),
        ConfigField(
            name="influencer_identification",
            label="Identify influencers",
            type=FieldType.boolean,
            default=None,
            description="Compatibility alias for detect_influencer; profile/posting signals are considered, not followers alone.",
        ),
        ConfigField(
            name="remove_duplicates",
            label="Remove duplicates",
            type=FieldType.boolean,
            default=True,
            description="Compatibility setting; repeated search cards are always deduplicated by tweet ID regardless of this value (a tweet ID is the record's key). Different tweets with identical text remain separate.",
        ),
        ConfigField(
            name="scrape_account_details",
            label="Scrape full account page details",
            type=FieldType.boolean,
            default=True,
            description="Collect public author profile details, including counts and bio, when X exposes them.",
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
            name="search_type",
            label="Search types",
            type=FieldType.array,
            item_type=FieldType.string,
            default=["keyword", "product"],
            description="Use keyword/product text search and/or add hashtag variants.",
        ),
        ConfigField(
            name="review_sort",
            label="Post search sort",
            type=FieldType.enum,
            default=None,
            description="Optional search order override ('recent' or 'relevance').",
            options=[
                FieldOption(value="recent", label="Recent"),
                FieldOption(value="relevance", label="Relevance"),
            ],
        ),
        ConfigField(
            name="collect_author_followers",
            label="Collect author follower counts",
            type=FieldType.boolean,
            default=True,
            description="Store author follower counts when they are publicly visible.",
        ),
        ConfigField(
            name="collect_verified_status",
            label="Collect verified status",
            type=FieldType.boolean,
            default=True,
            description="Store profile verification status when visible.",
        ),
        ConfigField(
            name="max_comments_per_post",
            label="Max comments per post",
            type=FieldType.integer,
            default=200,
            description="Maximum replies per tweet; defaults to 200.",
            validation=ValidationRule(minimum=0, maximum=5000),
        ),
        ConfigField(
            name="collect_commenter_profiles",
            label="Collect commenter profiles",
            type=FieldType.boolean,
            default=True,
            description="Read public follower/following counts for reply authors, caching each profile per scrape.",
        ),
        ConfigField(
            name="filter_unrelated_tweets",
            label="Filter unrelated posts",
            type=FieldType.boolean,
            default=True,
            description="Compatibility setting; original posts must match a configured product term regardless of this value.",
        ),
        ConfigField(
            name="filter_unrelated_replies",
            label="Filter unrelated replies",
            type=FieldType.boolean,
            default=False,
            description="Deprecated compatibility option. Replies are never filtered by product keywords.",
        ),
        ConfigField(
            name="calculate_engagement_rate",
            label="Calculate engagement rate",
            type=FieldType.boolean,
            default=True,
            description="Calculate (likes + reply count) as a percentage of followers when all counts are available.",
        ),
        ConfigField(
            name="transcribe_videos",
            label="Transcribe videos",
            type=FieldType.boolean,
            default=True,
            description="Transcribe the speech in X videos with ElevenLabs speech-to-text (needs elevenlabs_api_key; only posts kept in the output are transcribed).",
        ),
        ConfigField(
            name="transcription_language",
            label="Video transcription language",
            type=FieldType.string,
            default=None,
            description="Optional ISO language code (for example en or hi); leave blank to auto-detect.",
        ),
        ConfigField(
            name="product_aliases",
            label="Product name aliases",
            type=FieldType.array,
            item_type=FieldType.string,
            default=[],
            description="Optional alternate product names and spellings used in relevance matching.",
        ),
        ConfigField(
            name="synonyms",
            label="Product synonyms",
            type=FieldType.array,
            item_type=FieldType.string,
            default=[],
            description="Alternate product terms used in the original-post relevance check.",
        ),
        ConfigField(
            name="industry",
            label="Industry",
            type=FieldType.string,
            default=None,
            description="Industry value to store in the normalized taxonomy.",
        ),
        ConfigField(
            name="include_quote_tweets",
            label="Include quote tweets",
            type=FieldType.boolean,
            default=False,
            description="Allow quote tweets as top-level records; replies and pure reposts are always excluded.",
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
            default=1_000,
            description="Follower threshold used by the optional account classification metadata.",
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
