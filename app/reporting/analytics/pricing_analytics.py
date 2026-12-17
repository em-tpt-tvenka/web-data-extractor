"""Price comparison across platforms/sellers for the same grouped product.

Point-in-time only (no price-history collection exists yet) -- this compares
whatever each listing's price was at scrape time, not a trend over time.
"""

from __future__ import annotations

from collections import Counter, defaultdict

from app.reporting.schemas.report_metrics import PricingMetric
from app.reporting.utils.report_helpers import mean, round2


def _price_of(listing: dict) -> float | None:
    price = listing.get("final_effective_price")
    return float(price) if price is not None else None


def pricing_summary(listings: list[dict]) -> tuple[list[PricingMetric], dict]:
    """Return per-group price-spread metrics (sorted by listing_count desc,
    largest comparison groups first) and a metric_index fragment."""
    by_group: dict[str, list[dict]] = defaultdict(list)
    for listing in listings:
        by_group[listing["group_key"]].append(listing)

    metrics: list[PricingMetric] = []
    for group_key, rows in by_group.items():
        priced = [(r, _price_of(r)) for r in rows]
        priced = [(r, p) for r, p in priced if p is not None]
        names = Counter(r.get("product_name") for r in rows if r.get("product_name"))
        brands = Counter(r.get("brand") for r in rows if r.get("brand"))
        currencies = Counter(r.get("currency") for r in rows if r.get("currency"))
        discounts = [r.get("discount_percentage") for r in rows if r.get("discount_percentage") is not None]

        min_price = min((p for _, p in priced), default=None)
        max_price = max((p for _, p in priced), default=None)
        cheapest = min(priced, key=lambda rp: rp[1])[0] if priced else None
        priciest = max(priced, key=lambda rp: rp[1])[0] if priced else None
        spread_pct = (round2((max_price - min_price) / min_price * 100.0)
                      if min_price and max_price is not None and len(priced) >= 2 and min_price > 0
                      else None)

        metrics.append(PricingMetric(
            group_key=group_key,
            product_name=names.most_common(1)[0][0] if names else None,
            brand=brands.most_common(1)[0][0] if brands else None,
            listing_count=len(rows),
            min_price=round2(min_price),
            max_price=round2(max_price),
            price_spread_pct=spread_pct,
            cheapest_platform=cheapest.get("platform") if cheapest else None,
            cheapest_seller=cheapest.get("seller") if cheapest else None,
            most_expensive_platform=priciest.get("platform") if priciest else None,
            average_discount_pct=mean(discounts),
            currency=currencies.most_common(1)[0][0] if currencies else None,
        ))
    metrics.sort(key=lambda m: m.listing_count, reverse=True)

    index: dict = {
        "price.group_count": len(metrics),
        "price.listing_count": len(listings),
    }
    for m in metrics:
        index[f"price.{m.group_key}.min_price"] = m.min_price
        index[f"price.{m.group_key}.max_price"] = m.max_price
        index[f"price.{m.group_key}.spread_pct"] = m.price_spread_pct
        index[f"price.{m.group_key}.cheapest_platform"] = m.cheapest_platform
    return metrics, index
