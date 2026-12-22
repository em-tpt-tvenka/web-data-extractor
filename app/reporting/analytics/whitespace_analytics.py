"""Competitive white-space detection: themes where competitors are getting
meaningfully positive mentions while the client brand is weak or absent on
the same theme -- an under-addressed opportunity area. metric_index prefix
``whitespace.*``.

Requires a single ``client_brand`` in scope (see
``report_summary_service.py``'s inference from ``filters.brands``); callers
skip this section entirely with no single brand in scope, rather than guess.
"""

from __future__ import annotations

from collections import defaultdict

from app.reporting.schemas.report_metrics import WhiteSpaceGap
from app.reporting.utils.report_helpers import group_sentiment


def competitive_white_space(
    reviews: list[dict],
    *,
    client_brand: str,
    competitor_sentiment_threshold: float,
    client_sentiment_threshold: float,
    min_volume: int,
) -> tuple[list[WhiteSpaceGap], dict]:
    client_lc = client_brand.lower()
    by_theme: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    theme_category: dict[str, str] = {}

    for r in reviews:
        brand = r.get("brand")
        if not brand:
            continue
        seen: set[str] = set()
        for a in r.get("aspects", []):
            theme = a["theme"]
            if theme in seen:
                continue
            seen.add(theme)
            theme_category[theme] = a["category"]
            by_theme[theme][brand].append(r)

    gaps: list[WhiteSpaceGap] = []
    for theme, by_brand in by_theme.items():
        client_rows: list[dict] = []
        competitor_rows: list[dict] = []
        for brand, rows in by_brand.items():
            (client_rows if brand.lower() == client_lc else competitor_rows).extend(rows)

        if len(competitor_rows) < min_volume:
            continue
        comp_gs = group_sentiment(competitor_rows)
        client_gs = group_sentiment(client_rows) if client_rows else None
        client_net = client_gs["net_sentiment"] if client_gs else 0.0

        is_gap = (
            comp_gs["net_sentiment"] >= competitor_sentiment_threshold
            and client_net <= client_sentiment_threshold
        )
        if not is_gap:
            continue

        gaps.append(WhiteSpaceGap(
            theme=theme, category=theme_category.get(theme, ""),
            client_brand=client_brand,
            client_mentions=len(client_rows),
            client_net_sentiment=client_net,
            competitor_mentions=len(competitor_rows),
            competitor_net_sentiment=comp_gs["net_sentiment"],
            gap_score=round(comp_gs["net_sentiment"] - client_net, 2),
            rationale=(
                f"competitors net_sentiment={comp_gs['net_sentiment']}% "
                f"(>= {competitor_sentiment_threshold}%) over {len(competitor_rows)} mentions, "
                f"while {client_brand} net_sentiment={client_net}% "
                f"(<= {client_sentiment_threshold}%) over {len(client_rows)} mentions."
            ),
        ))
    gaps.sort(key=lambda g: g.gap_score, reverse=True)

    index: dict = {"whitespace.gap_count": len(gaps)}
    for g in gaps:
        index[f"whitespace.{g.theme}.gap_score"] = g.gap_score
        index[f"whitespace.{g.theme}.competitor_net_sentiment"] = g.competitor_net_sentiment
        index[f"whitespace.{g.theme}.client_net_sentiment"] = g.client_net_sentiment
    return gaps, index
