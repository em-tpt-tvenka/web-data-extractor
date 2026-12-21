from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.storage.repositories.record_repository import RecordRepository

router = APIRouter(prefix="/records", tags=["records"])
_repo = RecordRepository()


class RecordSummary(BaseModel):
    id: str
    platform: str | None = None
    product: str | None = None
    seller: str | None = None
    price: float | None = None
    mrp: float | None = None
    currency: str | None = None
    discount_percentage: float | None = None
    variants: int | None = None
    reviews: int | None = None
    date: str | None = None


class RecordListResponse(BaseModel):
    records: list[RecordSummary]
    total: int
    limit: int
    skip: int


class DailyCount(BaseModel):
    date: str
    count: int


class RecordStatsResponse(BaseModel):
    total_records: int
    daily: list[DailyCount]


def _summarize(doc: dict[str, Any]) -> RecordSummary:
    source = doc.get("source") or {}
    content = doc.get("content") or {}
    entities = doc.get("entities") or {}
    products = entities.get("products") or []
    retailer = entities.get("retailer") or {}
    author = doc.get("author") or {}
    price = (doc.get("commercial") or {}).get("price") or {}
    metrics = doc.get("metrics") or {}
    review_summary = doc.get("review_summary") or {}
    product_attrs = doc.get("product_attributes") or {}

    variants = product_attrs.get("variant_details") or product_attrs.get("variants")
    selling_price = price.get("selling_price") or {}
    listed_price = price.get("listed_price") or {}
    main_price = selling_price if selling_price.get("amount") is not None else listed_price

    return RecordSummary(
        id=str(doc.get("_id")),
        platform=source.get("platform"),
        product=(products[0].get("product_name") if products else None) or content.get("title"),
        seller=retailer.get("retailer_name") or author.get("display_name"),
        price=main_price.get("amount"),
        mrp=(price.get("original_price") or {}).get("amount"),
        currency=main_price.get("currency") or (price.get("original_price") or {}).get("currency"),
        discount_percentage=price.get("discount_percentage"),
        variants=len(variants) if isinstance(variants, list) else None,
        reviews=metrics.get("total_reviews") or metrics.get("review_count") or review_summary.get("total_reviews"),
        date=source.get("collected_at") or source.get("published_at"),
    )


@router.get("/stats", response_model=RecordStatsResponse)
async def record_stats(days: Annotated[int, Query(ge=1, le=90)] = 7) -> RecordStatsResponse:
    data = await _repo.stats(days=days)
    return RecordStatsResponse(**data)


@router.get("", response_model=RecordListResponse)
async def list_records(
    platform: Annotated[str | None, Query()] = None,
    q: Annotated[str | None, Query(description="Free-text match against product name / title")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    skip: Annotated[int, Query(ge=0)] = 0,
) -> RecordListResponse:
    docs, total = await _repo.list(platform=platform, q=q, limit=limit, skip=skip)
    return RecordListResponse(records=[_summarize(d) for d in docs], total=total, limit=limit, skip=skip)
