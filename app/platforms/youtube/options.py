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
    # None (the default) = no limit; the job's date range decides what is fetched.
    max_videos: int | None = Field(default=None, ge=1)
    max_comments_per_video: int | None = Field(default=None, ge=0)
    order: SortOrder | None = None
    comment_order: CommentOrder = "relevance"
    region_code: str | None = None
    include_replies: bool | None = None
    # Safety valves for viral comments with huge reply threads.
    # None = settings default (no limit unless configured); 0 threads = no
    # extra reply pages beyond what the thread listing already includes.
    max_reply_threads: int | None = Field(default=None, ge=0)
    max_replies_per_thread: int | None = Field(default=None, ge=0)
    fetch_comments: bool = True
    fetch_transcript: bool | None = None
    # None = settings.youtube_headless (headless by default).
    headless: bool | None = None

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
                description="Maximum YouTube videos per search query or scraped product. "
                "Leave empty for no limit (every video in the date range).",
                validation=ValidationRule(minimum=1),
            ),
            ConfigField(
                name="max_comments_per_video",
                label="Max comments per video",
                type=FieldType.integer,
                default=settings.youtube_max_comments_per_video,
                description="Maximum comments (including replies) per video. Leave empty for no "
                "limit (every comment in the date range); 0 disables comments.",
                validation=ValidationRule(minimum=0),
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
                name="max_reply_threads",
                label="Max reply threads per video",
                type=FieldType.integer,
                default=settings.youtube_max_reply_threads,
                description="How many comment threads per video have all their replies expanded. "
                "Leave empty for no limit.",
                validation=ValidationRule(minimum=0),
            ),
            ConfigField(
                name="max_replies_per_thread",
                label="Max replies per comment",
                type=FieldType.integer,
                default=settings.youtube_max_replies_per_thread,
                description="Replies kept per comment. Leave empty for no limit.",
                validation=ValidationRule(minimum=0),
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
            ConfigField(
                name="headless",
                label="Headless browser",
                type=FieldType.boolean,
                default=(
                    settings.youtube_headless
                    if settings.youtube_headless is not None
                    else settings.browser_headless
                ),
                description="Run the YouTube browser without a visible window. "
                "Set false to watch the scrape in a Chrome window.",
            ),
        ],
    )
