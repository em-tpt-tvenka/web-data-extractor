from __future__ import annotations

from pydantic import BaseModel, Field

from app.core.config import settings
from app.schemas.config_schema import ConfigField, FieldType, PlatformConfigSchema, ValidationRule


class GoogleNewsOptions(BaseModel):
    # None (the default) = no limit; the job's date range decides what is fetched.
    max_articles: int | None = Field(default=None, ge=1)
    language: str | None = None  # RSS `hl` param, e.g. "en"
    country: str | None = None   # RSS `gl`/`ceid` param, e.g. "US", "IN"

    model_config = {"extra": "forbid"}


def config_schema() -> PlatformConfigSchema:
    return PlatformConfigSchema(
        platform="google_news",
        fields=[
            ConfigField(
                name="max_articles",
                label="Max articles per query",
                type=FieldType.integer,
                default=settings.google_news_max_articles,
                description="Maximum news articles per search query. Leave empty for no limit "
                "(every article in the date range that the RSS feed returns).",
                validation=ValidationRule(minimum=1),
            ),
            ConfigField(
                name="language",
                label="Language (ISO 639-1)",
                type=FieldType.string,
                default=settings.google_news_language,
                description="Google News RSS `hl` parameter, e.g. 'en'.",
                validation=ValidationRule(min_length=2, max_length=5),
            ),
            ConfigField(
                name="country",
                label="Country (ISO-3166 alpha-2)",
                type=FieldType.string,
                default=settings.google_news_country,
                description="Google News RSS `gl`/`ceid` parameter, e.g. 'US', 'IN'.",
                validation=ValidationRule(min_length=2, max_length=2),
            ),
        ],
    )
