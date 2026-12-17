"""Per-seller rollup: listing count, average price, and price competitiveness
relative to other sellers of the *same* grouped product -- not a single global
average, so comparing a budget-phone seller against a flagship-phone seller
never happens by accident."""

from __future__ import annotations

from collections import defaultdict

from app.reporting.schemas.report_metrics import SellerMetric
from app.reporting.utils.report_helpers import mean, round2


def _price_of(listing: dict) -> float | None:
    price = listing.get("final_effective_price")
    return float(price) if price is not None else None


def seller_summary(listings: list[dict]) -> tuple[list[SellerMetric], dict]:
    group_prices: dict[str, list[float]] = defaultdict(list)
    for listing in listings:
        price = _price_of(listing)
        if price is not None:
            group_prices[listing["group_key"]].append(price)
    group_avg = {g: mean(p) for g, p in group_prices.items()}

    by_seller: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for listing in listings:
        by_seller[(listing.get("seller") or listing["platform"], listing["platform"])].append(listing)

    metrics: list[SellerMetric] = []
    for (seller, platform), rows in by_seller.items():
        prices = [p for p in (_price_of(r) for r in rows) if p is not None]
        deviations = []
        for r in rows:
            price = _price_of(r)
            baseline = group_avg.get(r["group_key"])
            if price is not None and baseline:
                deviations.append((price - baseline) / baseline * 100.0)
        ratings = [r.get("seller_rating") for r in rows if r.get("seller_rating") is not None]
        metrics.append(SellerMetric(
            seller=seller,
            platform=platform,
            listing_count=len(rows),
            average_price=round2(mean(prices)),
            price_competitiveness_pct=round2(mean(deviations)) if deviations else None,
            seller_rating=round2(mean(ratings)) if ratings else None,
        ))
    metrics.sort(key=lambda m: m.listing_count, reverse=True)

    index: dict = {"seller.count": len(metrics)}
    for m in metrics:
        key = f"{m.platform}:{m.seller}"
        index[f"seller.{key}.average_price"] = m.average_price
        index[f"seller.{key}.price_competitiveness_pct"] = m.price_competitiveness_pct
    return metrics, index
