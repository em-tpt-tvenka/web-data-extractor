"""Promotion / campaign performance over reviews whose linked product
carries a ``promotion`` block (see app/schemas/offer.py's ``PromotionBlock``,
joined onto each review by ``ReportDataService``) -- metric_index prefix
``promotion.{type}.*``."""

from __future__ import annotations

from collections import defaultdict

from app.reporting.schemas.report_metrics import PromotionMetric
from app.reporting.utils.report_helpers import group_sentiment, mean

_UNKNOWN_TYPE = "unspecified"


def promotion_summary(reviews: list[dict]) -> tuple[list[PromotionMetric], dict]:
    """Only reviews whose product is flagged ``is_promotional`` are counted;
    everything else is out of scope for this section (most products have no
    promotion data at all, which is expected, not a data-quality issue)."""
    promoted = [r for r in reviews if (r.get("promotion") or {}).get("is_promotional")]

    by_type: dict[str, list[dict]] = defaultdict(list)
    products_by_type: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for r in promoted:
        ptype = (r.get("promotion") or {}).get("promotion_type") or _UNKNOWN_TYPE
        by_type[ptype].append(r)
        products_by_type[ptype].add((r.get("platform"), r.get("product_id")))

    metrics: list[PromotionMetric] = []
    for ptype, rows in by_type.items():
        gs = group_sentiment(rows)
        discounts = [r.get("discount_percentage") for r in rows if r.get("discount_percentage") is not None]
        metrics.append(PromotionMetric(
            promotion_type=ptype,
            product_count=len(products_by_type[ptype]),
            review_count=len(rows),
            average_discount_pct=mean(discounts),
            net_sentiment=gs["net_sentiment"],
        ))
    metrics.sort(key=lambda m: m.review_count, reverse=True)

    index: dict = {
        "promotion.promoted_review_count": len(promoted),
        "promotion.type_count": len(metrics),
    }
    for m in metrics:
        index[f"promotion.{m.promotion_type}.review_count"] = m.review_count
        index[f"promotion.{m.promotion_type}.net_sentiment"] = m.net_sentiment
        if m.average_discount_pct is not None:
            index[f"promotion.{m.promotion_type}.average_discount_pct"] = m.average_discount_pct
    return metrics, index
