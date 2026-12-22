"""After-sales experience, as a **proxy** derived from the existing review
taxonomy's "After-sales" theme (Installation/Repair/Spares/Warranty -- see
app/reporting/nlp/topic_taxonomy.py). This is never real returns/RMA/
service-ticket data: no such source is scraped, so every row is marked
``is_proxy_metric=True`` with a fixed caveat -- metric_index prefix
``aftersales.*``."""

from __future__ import annotations

from collections import defaultdict

from app.reporting.schemas.report_metrics import AfterSalesMetric
from app.reporting.utils.report_helpers import safe_pct

_AFTER_SALES_CATEGORY = "After-sales"


def aftersales_summary(reviews: list[dict]) -> tuple[list[AfterSalesMetric], dict]:
    themes: dict[str, list[dict]] = defaultdict(list)
    for r in reviews:
        seen: set[str] = set()
        for a in r.get("aspects", []):
            if a.get("category") != _AFTER_SALES_CATEGORY or a["theme"] in seen:
                continue
            seen.add(a["theme"])
            themes[a["theme"]].append(r)

    metrics: list[AfterSalesMetric] = []
    for theme, rows in themes.items():
        pos = sum(1 for r in rows if r.get("sentiment") == "positive")
        neg = sum(1 for r in rows if r.get("sentiment") == "negative")
        neu = sum(1 for r in rows if r.get("sentiment") == "neutral")
        mixed = sum(1 for r in rows if r.get("sentiment") == "mixed")
        classified = pos + neg + neu + mixed
        neg_pct = safe_pct(neg, classified)
        net = round(safe_pct(pos, classified) - neg_pct, 2)
        metrics.append(AfterSalesMetric(
            category=theme, mentions=len(rows),
            negative_share_pct=neg_pct, net_sentiment=net,
        ))
    metrics.sort(key=lambda m: m.mentions, reverse=True)

    index: dict = {"aftersales.theme_count": len(metrics)}
    for m in metrics:
        index[f"aftersales.{m.category}.mentions"] = m.mentions
        index[f"aftersales.{m.category}.negative_share_pct"] = m.negative_share_pct
        index[f"aftersales.{m.category}.net_sentiment"] = m.net_sentiment
    return metrics, index
