"""One row per scraped review's computed NLP result (collection
``report_review_sentiments``). Populated during ``ReportDataService.fetch()``
-- before any LLM call -- so it is available to any consumer without
recomputing the classifier over the full review text every time."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ReviewSentiment(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    id: str = Field(alias="_id")  # f"{platform}:{review_id}"
    review_id: str
    tenant_id: str | None = None
    project_id: str | None = None
    platform: str | None = None
    product_id: str | None = None
    brand: str | None = None
    category: str | None = None
    rating: float | None = None
    sentiment: str
    aspects: list[dict] = Field(default_factory=list)
    complaints: list[str] = Field(default_factory=list)
    review_date: str | None = None
    language: str | None = None
    aggregation_version: str
    computed_at: str

    def to_mongo(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True)
