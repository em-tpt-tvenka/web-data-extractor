from __future__ import annotations

from pydantic import BaseModel, Field

from app.core.config import settings
from app.platforms.google_news.providers.registry import available_providers
from app.platforms.google_news.query_generator import VALID_DEPTHS
from app.schemas.config_schema import (
    ConfigField,
    FieldOption,
    FieldType,
    PlatformConfigSchema,
    ValidationRule,
)


class GoogleNewsOptions(BaseModel):
    # None (the default) = no limit; the job's date range decides what is fetched.
    max_articles: int | None = Field(default=None, ge=1)
    language: str | None = None  # RSS `hl` param, e.g. "en"
    country: str | None = None   # RSS `gl`/`ceid` param, e.g. "US", "IN"

    # News Intelligence extraction config (section 4 of the spec).
    search_depth: str | None = None  # basic | standard | deep
    max_queries: int | None = Field(default=None, ge=1, le=20)
    max_total_articles: int | None = Field(default=None, ge=1)
    enable_dedup: bool | None = None
    enable_classification: bool | None = None
    # Both free, no-credential providers run together by default -- GDELT is
    # never a separate opt-in, its results are merged and deduped with
    # Google News's. A provider reporting itself unavailable (see
    # GET /platforms/google_news/providers) is simply skipped, not an error.
    providers: list[str] = Field(default_factory=lambda: ["google_news", "gdelt"])

    model_config = {"extra": "forbid"}


def config_schema() -> PlatformConfigSchema:
    provider_options = [
        FieldOption(value=p.name, label=f"{p.name} ({'available' if p.available else 'unavailable: ' + p.reason})")
        for p in available_providers()
    ]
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
            ConfigField(
                name="search_depth",
                label="Search depth",
                type=FieldType.enum,
                default=settings.news_default_search_depth,
                description="How many query groups to generate: basic (launch+review), "
                "standard (+complaints+pricing), deep (+recalls+competitor queries).",
                options=[FieldOption(value=d, label=d) for d in VALID_DEPTHS],
            ),
            ConfigField(
                name="max_queries",
                label="Max queries per job",
                type=FieldType.integer,
                default=settings.news_max_queries_per_job,
                description="Upper bound on how many query variants are generated and executed.",
                validation=ValidationRule(minimum=1, maximum=20),
            ),
            ConfigField(
                name="max_total_articles",
                label="Max total articles",
                type=FieldType.integer,
                default=settings.news_max_total_articles,
                description="Upper bound on unique articles kept after dedup, across all queries.",
                validation=ValidationRule(minimum=1),
            ),
            ConfigField(
                name="enable_dedup",
                label="Deduplicate across queries/providers",
                type=FieldType.boolean,
                default=settings.news_dedup_enabled,
            ),
            ConfigField(
                name="enable_classification",
                label="Classify article type + score relevance",
                type=FieldType.boolean,
                default=settings.news_classification_enabled,
            ),
            ConfigField(
                name="providers",
                label="Providers",
                type=FieldType.array,
                default=["google_news", "gdelt"],
                description="Which news providers to query. Only providers reporting "
                "themselves available actually return results; see "
                "GET /platforms/google_news/providers for live status.",
                options=provider_options,
            ),
        ],
    )
