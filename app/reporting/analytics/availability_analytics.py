"""Stock-status breakdown per platform, from commercial.availability.status."""

from __future__ import annotations

from collections import defaultdict

from app.reporting.schemas.report_metrics import AvailabilityMetric
from app.reporting.utils.report_helpers import safe_pct

_IN_STOCK = {"in_stock", "limited_stock"}
_OUT_OF_STOCK = {"out_of_stock"}
_PARTIAL = {"partially_available"}


def availability_summary(listings: list[dict]) -> tuple[list[AvailabilityMetric], dict]:
    by_platform: dict[str, list[dict]] = defaultdict(list)
    for listing in listings:
        by_platform[listing["platform"]].append(listing)

    metrics: list[AvailabilityMetric] = []
    for platform, rows in by_platform.items():
        in_stock = out_of_stock = partial = unknown = 0
        for r in rows:
            status = r.get("availability_status")
            if status in _IN_STOCK:
                in_stock += 1
            elif status in _OUT_OF_STOCK:
                out_of_stock += 1
            elif status in _PARTIAL:
                partial += 1
            else:
                unknown += 1
        metrics.append(AvailabilityMetric(
            platform=platform,
            in_stock=in_stock,
            out_of_stock=out_of_stock,
            partially_available=partial,
            unknown=unknown,
            in_stock_pct=safe_pct(in_stock, len(rows)),
        ))
    metrics.sort(key=lambda m: m.in_stock + m.out_of_stock + m.partially_available + m.unknown, reverse=True)

    index: dict = {"availability.platform_count": len(metrics)}
    for m in metrics:
        index[f"availability.{m.platform}.in_stock_pct"] = m.in_stock_pct
        index[f"availability.{m.platform}.out_of_stock"] = m.out_of_stock
    return metrics, index
