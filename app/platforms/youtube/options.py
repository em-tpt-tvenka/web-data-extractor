from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.core.config import settings
from app.schemas.config_schema import (
    ConfigField,
    FieldOption,
    FieldType,
    PlatformConfigSchema,
    ValidationRule,
)

SortOrder = Literal["relevance", "date", "viewCount", "rating"]
CommentOrder = Literal["relevance", "time"]


class YouTubeOptions(BaseModel):
    max_videos: int | None = Field(default=None, ge=1, le=50)
    max_comments_per_video: int | None = Field(default=None, ge=0, le=2000)
    order: SortOrder | None = None
    comment_order: CommentOrder = "relevance"
    region_code: str | None = None
    include_replies: bool | None = None
    fetch_comments: bool = True
    fetch_transcript: bool | None = None

    model_config = {"extra": "forbid"}


def config_schema() -> PlatformConfigSchema:
    return PlatformConfigSchema(
        platform="youtube",
        fields=[
            ConfigField(
                name="max_videos",
                label="Max videos per product",
                type=FieldType.integer,
                default=settings.youtube_max_videos,
                description="Maximum YouTube videos to fetch per search query or scraped product (1-50).",
                validation=ValidationRule(minimum=1, maximum=50),
            ),
            ConfigField(
                name="max_comments_per_video",
                label="Max comments per video",
                type=FieldType.integer,
                default=settings.youtube_max_comments_per_video,
                description="Maximum comments (including replies) to fetch per video (0 disables comments).",
                validation=ValidationRule(minimum=0, maximum=2000),
            ),
            ConfigField(
                name="order",
                label="Video sort order",
                type=FieldType.enum,
                default=settings.youtube_order,
                options=[
                    FieldOption(value="relevance", label="Relevance"),
                    FieldOption(value="date", label="Upload date (newest)"),
                    FieldOption(value="viewCount", label="View count"),
                    FieldOption(value="rating", label="Rating"),
                ],
                description="YouTube Data API v3 search ordering.",
            ),
            ConfigField(
                name="comment_order",
                label="Comment sort order",
                type=FieldType.enum,
                default="relevance",
                options=[
                    FieldOption(value="relevance", label="Top / relevance"),
                    FieldOption(value="time", label="Most recent"),
                ],
            ),
            ConfigField(
                name="region_code",
                label="Region code (ISO-3166 alpha-2)",
                type=FieldType.string,
                default=settings.youtube_region_code,
                description="Optional country code (e.g. IN, US) to bias search results.",
                validation=ValidationRule(min_length=2, max_length=2),
            ),
            ConfigField(
                name="include_replies",
                label="Include comment replies",
                type=FieldType.boolean,
                default=settings.youtube_include_replies,
                description="Include inline comment replies returned by commentThreads.list.",
            ),
            ConfigField(
                name="fetch_comments",
                label="Fetch video comments",
                type=FieldType.boolean,
                default=True,
                description="Fetch comments and comment likes for each video.",
            ),
            ConfigField(
                name="fetch_transcript",
                label="Fetch video transcript",
                type=FieldType.boolean,
                default=settings.youtube_fetch_transcript,
                description="Read each video's transcript (captions) with timestamps from the watch page.",
            ),
        ],
    )
