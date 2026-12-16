from __future__ import annotations

from pydantic import BaseModel, Field

from app.schemas.config_schema import ConfigField, FieldType, PlatformConfigSchema, ValidationRule


class SamsungOptions(BaseModel):
    category: str | None = None
    variant_detail_concurrency: int | None = Field(default=None, ge=1, le=8)
    max_sibling_variant_pages: int | None = Field(default=None, ge=0, le=100)
    block_heavy_resources: bool | None = None

    model_config = {"extra": "forbid"}


def config_schema() -> PlatformConfigSchema:
    fields = [
        ConfigField(
            name="category",
            label="Category override",
            type=FieldType.string,
            default=None,
            description="Force a Samsung catalog category (smartphones, laptops, tvs, tablets, "
                        "watches, refrigerators, monitors, audio-devices); auto-detected from the "
                        "search term when omitted.",
        ),
        ConfigField(
            name="variant_detail_concurrency",
            label="Sibling-variant concurrency",
            type=FieldType.integer,
            default=None,
            description="How many sibling colour/storage SKU pages are visited at once per product "
                        "(default 3).",
            validation=ValidationRule(minimum=1, maximum=8),
        ),
        ConfigField(
            name="max_sibling_variant_pages",
            label="Max sibling-variant pages per product",
            type=FieldType.integer,
            default=None,
            description="Ceiling on sibling-variant pages visited per product (default 24); "
                        "siblings past it are reported as not_visited. 0 visits none.",
            validation=ValidationRule(minimum=0, maximum=100),
        ),
        ConfigField(
            name="block_heavy_resources",
            label="Block images/fonts/media",
            type=FieldType.boolean,
            default=None,
            description="Skip loading images, fonts and media to speed up page loads. Defaults to "
                        "the server setting (off).",
        ),
    ]
    return PlatformConfigSchema(platform="samsung", fields=fields)
