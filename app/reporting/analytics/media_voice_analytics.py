"""Media/news voice: coverage volume, per-source/per-article-type/per-country
breakdown, sentiment split and the most-covered keyword, over News
Intelligence mentions (any provider) -- metric_index prefix ``media.*``."""

from __future__ import annotations

from collections import defaultdict

from app.reporting.schemas.report_metrics import ArticleTypeMetric, MediaSourceMetric, MediaVoiceSummary
from app.reporting.utils.report_helpers import group_sentiment, safe_pct


def media_voice_summary(mentions: list[dict]) -> tuple[MediaVoiceSummary, dict]:
    total = len(mentions)
    gs = group_sentiment(mentions)

    by_source: dict[str, list[dict]] = defaultdict(list)
    for m in mentions:
        by_source[m.get("source_name") or "Unknown"].append(m)
    source_metrics = []
    for source_name, rows in by_source.items():
        row_gs = group_sentiment(rows)
        source_metrics.append(MediaSourceMetric(
            source_name=source_name, mentions=len(rows),
            share_of_mentions_pct=safe_pct(len(rows), total),
            net_sentiment=row_gs["net_sentiment"],
        ))
    source_metrics.sort(key=lambda m: m.mentions, reverse=True)

    by_keyword: dict[str, int] = defaultdict(int)
    for m in mentions:
        if m.get("keyword"):
            by_keyword[m["keyword"]] += 1
    top_keyword, top_keyword_mentions = (None, 0)
    if by_keyword:
        top_keyword, top_keyword_mentions = max(by_keyword.items(), key=lambda kv: kv[1])

    type_counts: dict[str, int] = defaultdict(int)
    country_counts: dict[str, int] = defaultdict(int)
    providers_used: set[str] = set()
    relevant = 0
    scored = 0
    for m in mentions:
        if m.get("article_type"):
            type_counts[m["article_type"]] += 1
        if m.get("country_code"):
            country_counts[m["country_code"]] += 1
        if m.get("provider"):
            providers_used.add(m["provider"])
        score = m.get("relevance_score")
        if score is not None:
            scored += 1
            if score >= 0.3:
                relevant += 1
    type_metrics = [
        ArticleTypeMetric(article_type=t, count=c, share_pct=safe_pct(c, total))
        for t, c in sorted(type_counts.items(), key=lambda kv: kv[1], reverse=True)
    ]

    summary = MediaVoiceSummary(
        total_mentions=total,
        net_sentiment=gs["net_sentiment"],
        positive_pct=gs["positive_pct"],
        negative_pct=gs["negative_pct"],
        top_keyword=top_keyword,
        top_keyword_mentions=top_keyword_mentions,
        by_source=source_metrics,
        by_article_type=type_metrics,
        by_country=dict(country_counts),
        providers_used=sorted(providers_used),
        relevant_pct=safe_pct(relevant, scored) if scored else 0.0,
    )
    index: dict = {
        "media.total_mentions": summary.total_mentions,
        "media.net_sentiment": summary.net_sentiment,
        "media.positive_pct": summary.positive_pct,
        "media.negative_pct": summary.negative_pct,
        "media.relevant_pct": summary.relevant_pct,
    }
    if top_keyword:
        index["media.top_keyword"] = top_keyword
        index["media.top_keyword_mentions"] = top_keyword_mentions
    for m in source_metrics:
        index[f"media.source.{m.source_name}.mentions"] = m.mentions
        index[f"media.source.{m.source_name}.net_sentiment"] = m.net_sentiment
    for t in type_metrics:
        index[f"media.type.{t.article_type}.count"] = t.count
    return summary, index
