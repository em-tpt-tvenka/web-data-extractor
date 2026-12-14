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


class ElectronicsCategory(str, Enum):
    auto = "auto"
    smartphones = "smartphones"
    tv = "tv"
    laptops = "laptops"
    tablets = "tablets"
    wearables = "wearables"
    audio = "audio"
    cameras = "cameras"
    gaming = "gaming"


def _clean_handle(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._]", "", (value or "").strip().lstrip("#@"))


class InstagramOptions(BaseModel):
    """platform_options.instagram. All content flags default to True so a body
    without them collects everything the platform exposes."""

    model_config = {"extra": "forbid"}

    hashtags: list[str] = Field(default_factory=list)
    profiles: list[str] = Field(default_factory=list)
    category: ElectronicsCategory = ElectronicsCategory.auto

    include_product_urls: bool = True
    include_images: bool = True
    include_videos: bool = True
    include_engagement: bool = True
    include_comments: bool = True
    # None (default) = every comment and reply Instagram serves; 0 = none.
    max_comments_per_post: int | None = Field(default=None, ge=0)
    include_product_specs: bool = True
    perform_sentiment_analysis: bool = True
    detect_influencer: bool = True
    influencer_min_followers: int = Field(default=10_000, ge=0)
    remove_duplicates: bool = True
    # Speech-to-text of reels / video posts via ElevenLabs (needs
    # elevenlabs_api_key in .env; skipped with a warning without it).
    transcribe_videos: bool = True
    # ISO-639-1/3 code of the spoken language; None = ElevenLabs detects it.
    transcription_language: str | None = None
    # Filters from the social request format (empty = no filter).
    content_types: list[str] = Field(default_factory=list)
    sentiment_filter: list[str] = Field(default_factory=list)
    country: str | None = None

    @field_validator("content_types")
    @classmethod
    def _content_types(cls, value: list[str]) -> list[str]:
        allowed = {"advertisements", "public_posts", "influencer_reviews", "customer_feedback", "videos"}
        bad = [v for v in value if v not in allowed]
        if bad:
            raise ValueError(f"unknown content_types {bad}; allowed: {sorted(allowed)}")
        return value

    @field_validator("sentiment_filter")
    @classmethod
    def _sentiments(cls, value: list[str]) -> list[str]:
        allowed = {"positive", "negative", "neutral", "mixed"}
        bad = [v for v in value if v not in allowed]
        if bad:
            raise ValueError(f"unknown sentiment {bad}; allowed: {sorted(allowed)}")
        return value

    @field_validator("hashtags", "profiles")
    @classmethod
    def _handles(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for v in value or []:
            h = _clean_handle(v)
            if h and h.lower() not in {o.lower() for o in out}:
                out.append(h)
        return out


_FLAG_DOCS = {
    "include_product_urls": "Attach product links found in product tags, caption URLs and the author's bio link.",
    "include_images": "Store image URLs of the post (all carousel slides).",
    "include_videos": "Store video URLs of reels / video posts.",
    "include_engagement": "Store likes, comment count and video views.",
    "include_comments": "Collect the post's comments and replies (all of them unless max_comments_per_post is set).",
    "include_product_specs": "Extract specifications mentioned in the caption (RAM, storage, display, camera, battery...).",
    "perform_sentiment_analysis": "Classify caption and comment sentiment (positive/negative/neutral/mixed).",
    "detect_influencer": "Fetch author profiles and classify influencer tier (nano/micro/macro/mega) and sponsorship.",
    "remove_duplicates": "Drop posts found more than once in a run (same post, or identical caption reposts).",
    "transcribe_videos": "Transcribe the speech in reels / video posts with ElevenLabs speech-to-text "
                         "(needs elevenlabs_api_key; only posts kept in the output are transcribed).",
}


def config_schema() -> PlatformConfigSchema:
    fields = [
        ConfigField(
            name="hashtags", label="Hashtags", type=FieldType.array, item_type=FieldType.string,
            default=[], description="Extra hashtags to scan (without '#'). Hashtags are also derived "
                                    "from search.product / brand / keywords.",
        ),
        ConfigField(
            name="profiles", label="Profiles", type=FieldType.array, item_type=FieldType.string,
            default=[], description="Instagram accounts to scan (without '@'), e.g. brand or reviewer accounts.",
        ),
        ConfigField(
            name="category", label="Electronics category", type=FieldType.enum,
            default=ElectronicsCategory.auto.value,
            options=[FieldOption(value=c.value, label=c.value) for c in ElectronicsCategory],
            description="Taxonomy category for the records; 'auto' infers it from the search and caption.",
        ),
    ]
    for name, doc in _FLAG_DOCS.items():
        fields.append(ConfigField(name=name, label=name.replace("_", " ").capitalize(),
                                  type=FieldType.boolean, default=True, description=doc))
    fields += [
        ConfigField(
            name="max_comments_per_post", label="Max comments per post", type=FieldType.integer,
            default=None, validation=ValidationRule(minimum=0),
            description="Empty = all comments and replies; 0 = none.",
        ),
        ConfigField(
            name="transcription_language", label="Video transcription language", type=FieldType.string,
            default=None,
            description="Spoken language code (e.g. 'en', 'hi'); empty = detected automatically.",
        ),
        ConfigField(
            name="influencer_min_followers", label="Influencer minimum followers", type=FieldType.integer,
            default=10_000, validation=ValidationRule(minimum=0),
            description="Authors at or above this follower count (or verified) are marked influencers.",
        ),
    ]
    return PlatformConfigSchema(platform="instagram", fields=fields)
