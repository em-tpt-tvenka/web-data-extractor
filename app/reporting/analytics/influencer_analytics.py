"""Influencer / verified-voice share across scraped social posts --
metric_index prefix ``influencer.*``. Relies on the author-block influencer
detection already computed by the Instagram/Twitter mappers (gated by
``ExtractionOptions.detect_influencer``) and propagated through
``collection_splitter._social_post_doc()``."""

from __future__ import annotations

from collections import defaultdict

from app.reporting.schemas.report_metrics import InfluencerMetric, InfluencerSummary
from app.reporting.utils.report_helpers import group_sentiment, safe_pct


def influencer_summary(posts: list[dict]) -> tuple[InfluencerSummary, dict]:
    total = len(posts)
    influencer_posts = [p for p in posts if p.get("is_influencer")]
    verified_posts = [p for p in posts if p.get("is_verified")]

    by_tier: dict[str, list[dict]] = defaultdict(list)
    for p in influencer_posts:
        tier = p.get("influencer_tier") or "unknown"
        by_tier[tier].append(p)

    tier_metrics: list[InfluencerMetric] = []
    for tier, rows in by_tier.items():
        gs = group_sentiment(rows)
        tier_metrics.append(InfluencerMetric(
            tier=tier,
            posts=len(rows),
            total_followers=sum(p.get("follower_count") or 0 for p in rows),
            net_sentiment=gs["net_sentiment"],
        ))
    tier_rank = {"mega": 0, "macro": 1, "mid": 2, "micro": 3, "nano": 4, "unknown": 5}
    tier_metrics.sort(key=lambda m: tier_rank.get(m.tier, 9))

    summary = InfluencerSummary(
        influencer_posts=len(influencer_posts),
        influencer_share_pct=safe_pct(len(influencer_posts), total),
        verified_posts=len(verified_posts),
        verified_share_pct=safe_pct(len(verified_posts), total),
        by_tier=tier_metrics,
    )
    index = {
        "influencer.influencer_posts": summary.influencer_posts,
        "influencer.influencer_share_pct": summary.influencer_share_pct,
        "influencer.verified_posts": summary.verified_posts,
        "influencer.verified_share_pct": summary.verified_share_pct,
    }
    for m in tier_metrics:
        index[f"influencer.tier.{m.tier}.posts"] = m.posts
        index[f"influencer.tier.{m.tier}.net_sentiment"] = m.net_sentiment
    return summary, index
