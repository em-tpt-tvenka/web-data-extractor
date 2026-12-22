"""Social engagement KPIs and per-platform channel mix, computed over the
normalized ``SocialDataBundle.posts`` (Instagram/Twitter/YouTube)."""

from __future__ import annotations

from collections import defaultdict

from app.reporting.schemas.report_metrics import ChannelMetric, EngagementSummary
from app.reporting.utils.report_helpers import group_sentiment, round2, safe_pct


def engagement_summary(posts: list[dict]) -> tuple[EngagementSummary, dict]:
    """Overall engagement KPIs across every scraped post/video --
    metric_index prefix ``engagement.*``."""
    total_posts = len(posts)
    likes = sum(p.get("like_count", 0) for p in posts)
    comments = sum(p.get("comment_count", 0) for p in posts)
    shares = sum(p.get("share_count", 0) for p in posts)
    views = sum(p.get("view_count", 0) for p in posts)
    total_engagement = likes + comments + shares

    summary = EngagementSummary(
        total_posts=total_posts,
        total_likes=likes,
        total_comments=comments,
        total_shares=shares,
        total_views=views,
        average_engagement_per_post=round2(total_engagement / total_posts) if total_posts else 0.0,
        engagement_rate_pct=safe_pct(total_engagement, views) if views else None,
    )
    index = {
        "engagement.total_posts": summary.total_posts,
        "engagement.total_likes": summary.total_likes,
        "engagement.total_comments": summary.total_comments,
        "engagement.total_shares": summary.total_shares,
        "engagement.total_views": summary.total_views,
        "engagement.average_engagement_per_post": summary.average_engagement_per_post,
    }
    if summary.engagement_rate_pct is not None:
        index["engagement.engagement_rate_pct"] = summary.engagement_rate_pct
    return summary, index


def channel_summary(posts: list[dict]) -> tuple[list[ChannelMetric], dict]:
    """Per-platform channel mix (volume share + engagement + sentiment) --
    metric_index prefix ``channel.{platform}.*``."""
    by_platform: dict[str, list[dict]] = defaultdict(list)
    for p in posts:
        if p.get("platform"):
            by_platform[p["platform"]].append(p)
    total_posts = len(posts)

    metrics: list[ChannelMetric] = []
    for platform, rows in by_platform.items():
        gs = group_sentiment(rows)
        likes = sum(p.get("like_count", 0) for p in rows)
        comments = sum(p.get("comment_count", 0) for p in rows)
        shares = sum(p.get("share_count", 0) for p in rows)
        engagement = likes + comments + shares
        metrics.append(ChannelMetric(
            platform=platform,
            posts=len(rows),
            share_of_posts_pct=safe_pct(len(rows), total_posts),
            likes=likes,
            comments=comments,
            shares=shares,
            net_sentiment=gs["net_sentiment"],
            average_engagement_per_post=round2(engagement / len(rows)) if rows else 0.0,
        ))
    metrics.sort(key=lambda m: m.posts, reverse=True)

    index: dict = {"channel.count": len(metrics)}
    for m in metrics:
        index[f"channel.{m.platform}.posts"] = m.posts
        index[f"channel.{m.platform}.share_of_posts_pct"] = m.share_of_posts_pct
        index[f"channel.{m.platform}.net_sentiment"] = m.net_sentiment
    return metrics, index
