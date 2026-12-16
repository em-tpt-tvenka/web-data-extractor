from __future__ import annotations

from pydantic import BaseModel, Field

from app.schemas.config_schema import ConfigField, FieldType, PlatformConfigSchema


class BestBuyOptions(BaseModel):
    # Previously hardcoded True in adapter.py's _engine_config with no
    # request-level way to opt out -- combined with the review-pagination
    # safety cap below (~3 min/product worst case at review_click_cap=150),
    # a caller had no way to request a fast listing-only scrape.
    fetch_reviews: bool = True
    # Mirrors BestBuyEngine._load_all_reviews's SAFETY_CAP (150): a ceiling
    # on "Show More Reviews" clicks per product, not an expected page count.
    review_click_cap: int = Field(default=150, ge=1, le=150)

    model_config = {"extra": "forbid"}


def config_schema() -> PlatformConfigSchema:
    fields = [
        ConfigField(
            name="fetch_reviews",
            label="Fetch reviews",
            type=FieldType.boolean,
            default=True,
            description="Collect reviews for each product. Disable for a faster, "
                        "listing-only scrape.",
        ),
        ConfigField(
            name="review_click_cap",
            label="Review 'show more' click cap",
            type=FieldType.integer,
            default=150,
            description="Maximum number of 'Show More Reviews' clicks per product "
                        "(a safety ceiling, not an expected count). Lower this to bound "
                        "worst-case per-product time when fetch_reviews is enabled.",
        ),
    ]
    return PlatformConfigSchema(platform="bestbuy", fields=fields)
