from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field

from app.schemas.config_schema import (
    ConfigField,
    FieldOption,
    FieldType,
    PlatformConfigSchema,
)


class ReviewSort(str, Enum):
    helpful = "helpful"
    recent = "recent"
    positive = "positive"
    negative = "negative"
    # No starting preference: the 4 listings above are loaded in their
    # default order instead of one being prioritized first. Collection is
    # identical either way (all four are always merged) -- this only
    # matters for which reviews land in a listing's first 100 when a
    # product's reviews exceed parsing.LISTING_CAP.
    all_sort_orders = "all_sort_orders"


class FlipkartOptions(BaseModel):
    # All four ReviewSort listings are always scraped and merged
    # (review_summary.collection_mode == "all_sort_orders") -- this never
    # restricts collection to a single sort. It only picks which listing is
    # loaded first / tagged as review_summary.sort_used, since each listing
    # has its own independent 100-review cap (parsing.LISTING_CAP) and
    # starting with a different one changes which reviews land in that
    # first 100 before the rest are merged in.
    review_sort: ReviewSort = Field(
        default=ReviewSort.recent,
        description=(
            "Which review listing is loaded first. All four sort orders "
            "(helpful/recent/positive/negative) are always collected and "
            "merged (collection_mode=all_sort_orders) -- this does not "
            "limit collection to one sort."
        ),
    )
    verified_purchase_only: bool = False
    include_sponsored: bool = False

    model_config = {"extra": "forbid"}


def config_schema() -> PlatformConfigSchema:
    fields = [
        ConfigField(
            name="review_sort",
            label="Review sort order",
            type=FieldType.enum,
            default=ReviewSort.recent.value,
            description=(
                "Which review listing is loaded first. All sort orders are always "
                "collected and merged (all_sort_orders) -- this only picks the "
                "starting one, it does not limit collection to a single sort."
            ),
            options=[
                FieldOption(value=ReviewSort.all_sort_orders.value, label="All Sort Orders"),
                FieldOption(value=ReviewSort.helpful.value, label="Most Helpful"),
                FieldOption(value=ReviewSort.recent.value, label="Most Recent"),
                FieldOption(value=ReviewSort.positive.value, label="Positive First"),
                FieldOption(value=ReviewSort.negative.value, label="Negative First"),
            ],
        ),
        ConfigField(
            name="verified_purchase_only",
            label="Verified purchases only",
            type=FieldType.boolean,
            default=False,
            description="Keep only reviews marked as verified purchase / certified buyer.",
        ),
        ConfigField(
            name="include_sponsored",
            label="Include sponsored listings",
            type=FieldType.boolean,
            default=False,
            description="Include sponsored/ad product listings in search results.",
        ),
    ]
    return PlatformConfigSchema(platform="flipkart", fields=fields)
