"""Retrieve and join scraped products + retailers for the pricing/competitive
intelligence domain.

Reads the ``products`` collection (price, discount, availability, commercial
block -- see app/schemas/offer.py) and joins seller identity from the
``retailers`` collection by ``(platform, retailer_id)``. Unlike
``ReportDataService`` this never touches ``reviews`` -- it is a separate,
parallel pipeline for a separate analytical domain (see
app/reporting/services/report_summary_service.py's summary_type branch).
Point-in-time only: no price-history collection exists yet, so a "snapshot"
here is always "as currently scraped", never a time series.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.core.logging import get_logger
from app.reporting import AGGREGATION_VERSION
from app.reporting.schemas.report_request import SummaryFiltersIn
from app.reporting.utils.report_helpers import now_iso, parse_review_date
from app.storage.database import get_db

_log = get_logger("reporting.price_data")


@dataclass
class PriceDataBundle:
    listings: list[dict] = field(default_factory=list)
    product_count: int = 0
    seller_count: int = 0
    snapshot_signature: str = ""
    snapshot_meta: dict[str, Any] = field(default_factory=dict)


def _group_key(product: dict) -> str:
    """canonical_product_id when the scraper populated it; otherwise a
    (brand, model_number) heuristic; otherwise the listing stays its own
    singleton group (platform:product_id) rather than being silently
    dropped. See app/processing/collection_splitter.py's _product_doc for
    where canonical_product_id/variant_key are (now) propagated from."""
    canonical = product.get("canonical_product_id")
    if canonical:
        return str(canonical)
    brand, model = product.get("brand"), product.get("model_number")
    if brand and model:
        return f"heuristic:{brand}|{model}".lower()
    return f"solo:{product.get('platform')}:{product.get('product_id')}"


class PriceDataService:
    @property
    def _db(self):
        return get_db()

    @staticmethod
    def _scope_query(filters: SummaryFiltersIn) -> dict:
        q: dict[str, Any] = {}
        if filters.tenant_id is not None:
            q["tenant_id"] = filters.tenant_id
        if filters.project_id is not None:
            q["project_id"] = filters.project_id
        if filters.platforms:
            q["platform"] = {"$in": list(filters.platforms)}
        if filters.products:
            q["product_id"] = {"$in": list(filters.products)}
        return q

    async def _retailer_map(self, filters: SummaryFiltersIn) -> dict[tuple[str, str], dict]:
        q: dict[str, Any] = {}
        if filters.platforms:
            q["platform"] = {"$in": list(filters.platforms)}
        cursor = self._db["retailers"].find(q)
        out: dict[tuple[str, str], dict] = {}
        async for r in cursor:
            out[(r.get("platform"), r.get("retailer_id"))] = r
        return out

    async def fetch(self, filters: SummaryFiltersIn) -> PriceDataBundle:
        retailers = await self._retailer_map(filters)
        wanted_brands_lc = {b.lower() for b in (filters.brands or [])}
        wanted_cats_lc = {c.lower() for c in (filters.categories or [])}
        wanted_sellers_lc = {s.lower() for s in (filters.sellers or [])}
        dr = filters.date_range
        start: date | None = dr.start if dr else None
        end: date | None = dr.end if dr else None

        listings: list[dict] = []
        computed_at = now_iso()
        sellers_seen: set[str] = set()
        count = 0
        last_seen_max = ""

        cursor = self._db["products"].find(self._scope_query(filters))
        async for p in cursor:
            count += 1
            ls = p.get("last_scraped_at") or ""
            if isinstance(ls, str) and ls > last_seen_max:
                last_seen_max = ls

            brand = p.get("brand") or ((p.get("brands") or [None])[0])
            category = p.get("category")
            if wanted_brands_lc and (brand or "").lower() not in wanted_brands_lc:
                continue
            if wanted_cats_lc and (category or "").lower() not in wanted_cats_lc:
                continue

            observed = parse_review_date(p.get("price_observed_at") or p.get("last_scraped_at"))
            if (start or end) and observed is None:
                continue
            if start and observed and observed < start:
                continue
            if end and observed and observed > end:
                continue

            retailer = retailers.get((p.get("platform"), p.get("retailer_id")), {})
            seller_info = retailer.get("seller") or {}
            seller_name = seller_info.get("seller_name") or retailer.get("retailer_name") or p.get("platform")
            if filters.sellers and p.get("retailer_id") not in filters.sellers \
                    and (seller_name or "").lower() not in wanted_sellers_lc:
                continue

            commercial = p.get("commercial") or {}
            final_effective = ((commercial.get("price") or {}).get("final_effective_price") or {}).get("amount")
            warranty = commercial.get("warranty") or p.get("warranty")
            promotion = commercial.get("promotion") or p.get("promotion")
            if not isinstance(warranty, dict):
                warranty = None
            if not isinstance(promotion, dict):
                promotion = None

            listings.append({
                "group_key": _group_key(p),
                "platform": p.get("platform"),
                "product_id": p.get("product_id"),
                "product_name": p.get("title"),
                "brand": brand,
                "category": category,
                "retailer_id": p.get("retailer_id"),
                "seller": seller_name,
                "seller_rating": seller_info.get("seller_rating"),
                "current_price": p.get("current_price"),
                "final_effective_price": final_effective if final_effective is not None else p.get("current_price"),
                "original_price": p.get("original_price"),
                "discount_percentage": p.get("discount_percentage"),
                "currency": p.get("currency"),
                "availability_status": p.get("availability_status"),
                # Listing-content / commercial detail read by the module
                # library (app/reporting/library/commerce_modules.py).
                "subcategory": p.get("subcategory"),
                "title_length": len(p.get("title") or ""),
                "image_count": len(p.get("images") or []),
                "has_description": bool(p.get("description")),
                "highlight_count": len(p.get("highlights") or []),
                "spec_count": len(p.get("specifications") or {}),
                "warranty_months": (warranty or {}).get("duration_months"),
                "warranty_type": (warranty or {}).get("warranty_type"),
                "in_stock": p.get("in_stock"),
                "is_promotional": bool((promotion or {}).get("is_promotional")),
                "promotion_type": (promotion or {}).get("promotion_type"),
                "average_rating": (p.get("review_summary") or {}).get("average_rating"),
                "total_ratings": p.get("total_ratings"),
            })
            sellers_seen.add(f"{p.get('platform')}:{p.get('retailer_id')}")

        sig_src = (
            f"{filters.model_dump_json()}|{AGGREGATION_VERSION}|"
            f"n={len(listings)}|scan={count}|ls={last_seen_max}"
        )
        signature = "snap:" + hashlib.sha256(sig_src.encode()).hexdigest()[:24]
        _log.info(
            "event=price_data_fetched scanned=%d matched=%d sellers=%d",
            count, len(listings), len(sellers_seen),
        )
        return PriceDataBundle(
            listings=listings,
            product_count=len(listings),
            seller_count=len(sellers_seen),
            snapshot_signature=signature,
            snapshot_meta={"scanned_products": count, "matched_products": len(listings),
                           "max_last_seen_at": last_seen_max},
        )
