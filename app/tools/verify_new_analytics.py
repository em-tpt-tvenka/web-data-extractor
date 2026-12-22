"""Ad-hoc regression check for the 19-section reporting-coverage work's six
new Part-A analytics modules (engagement, channel, influencer, promotion,
after-sales, white space, outlook) -- not a pytest file, per this project's
convention of verifying analytics-level changes with a standalone script
instead of new test files.

Builds small in-memory review/post fixtures (no MongoDB needed -- these
analytics functions are pure, taking already-fetched lists) and calls each
new analytics function directly, asserting expected shapes/invariants.

Usage (from the repo root, with the project's venv active)::

    python -m app.tools.verify_new_analytics
"""

from __future__ import annotations

from datetime import date

from app.reporting.analytics import (
    aftersales_analytics,
    engagement_analytics,
    influencer_analytics,
    outlook_analytics,
    promotion_analytics,
    trend_analytics,
    whitespace_analytics,
)

_results: list[bool] = []


def _check(label: str, condition: bool, detail: str = "") -> None:
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {label}" + (f" -- {detail}" if detail and not condition else ""))
    _results.append(condition)


def _post(
    platform: str, *, text: str, likes: int = 0, comments: int = 0, shares: int = 0,
    views: int = 0, brand: str | None = "Acme", is_influencer: bool = False,
    influencer_tier: str | None = None, is_verified: bool = False,
    follower_count: int | None = None, d: date | None = None,
) -> dict:
    return {
        "platform": platform, "post_id": f"{platform}-{id(text)}", "text": text,
        "sentiment": None, "rating": None, "date": d or date(2026, 11, 1), "brand": brand,
        "like_count": likes, "comment_count": comments, "share_count": shares, "view_count": views,
        "follower_count": follower_count, "is_influencer": is_influencer,
        "influencer_tier": influencer_tier, "is_verified": is_verified,
    }


def _review(
    *, brand: str, sentiment: str, aspects: list[dict] | None = None,
    promotion: dict | None = None, discount_percentage: float | None = None,
    d: date | None = None,
) -> dict:
    return {
        "review_id": f"r-{id(sentiment)}-{brand}-{len(aspects or [])}",
        "platform": "amazon", "product_id": "p1", "brand": brand, "category": "electronics",
        "rating": None, "title": None, "text": "", "date": d or date(2026, 11, 1),
        "sentiment": sentiment, "aspects": aspects or [], "complaints": [],
        "promotion": promotion, "discount_percentage": discount_percentage,
    }


def check_engagement_and_channel() -> None:
    print("\n--- engagement_analytics ---")
    posts = [
        _post("instagram", text="a", likes=10, comments=2, shares=1, views=100),
        _post("instagram", text="b", likes=5, comments=1, shares=0, views=50),
        _post("twitter", text="c", likes=20, comments=4, shares=3, views=200),
    ]
    summary, idx = engagement_analytics.engagement_summary(posts)
    _check("engagement total_posts == 3", summary.total_posts == 3)
    _check("engagement total_likes == 35", summary.total_likes == 35, f"got {summary.total_likes}")
    _check("engagement index has total_posts key", "engagement.total_posts" in idx)

    channels, cidx = engagement_analytics.channel_summary(posts)
    _check("channel_summary has 2 platforms", len(channels) == 2, f"got {len(channels)}")
    ig = next(c for c in channels if c.platform == "instagram")
    _check("instagram share_of_posts_pct == 66.67", abs(ig.share_of_posts_pct - 66.67) < 0.1,
           f"got {ig.share_of_posts_pct}")
    _check("channel index scoped by platform", "channel.instagram.posts" in cidx)


def check_influencer() -> None:
    print("\n--- influencer_analytics ---")
    posts = [
        _post("instagram", text="a", is_influencer=True, influencer_tier="micro", follower_count=5000),
        _post("instagram", text="b", is_influencer=True, influencer_tier="macro", follower_count=200000),
        _post("twitter", text="c", is_verified=True),
        _post("twitter", text="d"),
    ]
    summary, idx = influencer_analytics.influencer_summary(posts)
    _check("influencer_posts == 2", summary.influencer_posts == 2, f"got {summary.influencer_posts}")
    _check("verified_posts == 1", summary.verified_posts == 1, f"got {summary.verified_posts}")
    _check("by_tier has 2 tiers", len(summary.by_tier) == 2, f"got {len(summary.by_tier)}")
    _check("influencer index has influencer_posts", "influencer.influencer_posts" in idx)


def check_promotion() -> None:
    print("\n--- promotion_analytics ---")
    reviews = [
        _review(brand="Acme", sentiment="positive",
                promotion={"is_promotional": True, "promotion_type": "flash_sale"},
                discount_percentage=20.0),
        _review(brand="Acme", sentiment="negative",
                promotion={"is_promotional": True, "promotion_type": "flash_sale"},
                discount_percentage=30.0),
        _review(brand="Acme", sentiment="positive", promotion=None),
    ]
    metrics, idx = promotion_analytics.promotion_summary(reviews)
    _check("promotion_summary has 1 type", len(metrics) == 1, f"got {len(metrics)}")
    _check("flash_sale review_count == 2", metrics[0].review_count == 2, f"got {metrics[0].review_count}")
    _check("flash_sale average_discount_pct == 25.0", metrics[0].average_discount_pct == 25.0,
           f"got {metrics[0].average_discount_pct}")
    _check("promotion index scoped by type", "promotion.flash_sale.review_count" in idx)


def check_aftersales() -> None:
    print("\n--- aftersales_analytics ---")
    reviews = [
        _review(brand="Acme", sentiment="negative",
                aspects=[{"theme": "Repair", "category": "After-sales"}]),
        _review(brand="Acme", sentiment="negative",
                aspects=[{"theme": "Repair", "category": "After-sales"}]),
        _review(brand="Acme", sentiment="positive",
                aspects=[{"theme": "Installation", "category": "After-sales"}]),
        _review(brand="Acme", sentiment="positive",
                aspects=[{"theme": "Battery", "category": "Product"}]),  # excluded: wrong category
    ]
    metrics, idx = aftersales_analytics.aftersales_summary(reviews)
    _check("aftersales has 2 themes (Repair, Installation)", len(metrics) == 2, f"got {len(metrics)}")
    _check("every row is a proxy metric", all(m.is_proxy_metric for m in metrics))
    _check("every row has the fixed proxy_note", all("not sourced from real" in m.proxy_note for m in metrics))
    repair = next(m for m in metrics if m.category == "Repair")
    _check("Repair mentions == 2", repair.mentions == 2, f"got {repair.mentions}")
    _check("Repair negative_share_pct == 100.0", repair.negative_share_pct == 100.0,
           f"got {repair.negative_share_pct}")
    _check("aftersales index scoped by theme", "aftersales.Repair.mentions" in idx)


def check_whitespace() -> None:
    print("\n--- whitespace_analytics ---")
    # Competitors strongly positive on "Camera"; client (Acme) absent/negative there.
    reviews = [
        _review(brand="Rival", sentiment="positive",
                aspects=[{"theme": "Camera", "category": "Product"}]),
        _review(brand="Rival", sentiment="positive",
                aspects=[{"theme": "Camera", "category": "Product"}]),
        _review(brand="Rival", sentiment="positive",
                aspects=[{"theme": "Camera", "category": "Product"}]),
        _review(brand="Rival", sentiment="positive",
                aspects=[{"theme": "Camera", "category": "Product"}]),
        _review(brand="Rival", sentiment="positive",
                aspects=[{"theme": "Camera", "category": "Product"}]),
        _review(brand="Acme", sentiment="negative",
                aspects=[{"theme": "Camera", "category": "Product"}]),
    ]
    gaps, idx = whitespace_analytics.competitive_white_space(
        reviews, client_brand="Acme",
        competitor_sentiment_threshold=10.0, client_sentiment_threshold=0.0, min_volume=5,
    )
    _check("white space flags Camera as a gap", len(gaps) == 1 and gaps[0].theme == "Camera",
           f"got {gaps}")
    if gaps:
        _check("gap_score is positive (competitors ahead)", gaps[0].gap_score > 0,
               f"got {gaps[0].gap_score}")
    _check("whitespace index has gap_count", idx.get("whitespace.gap_count") == 1)

    # Below min_volume -> no gap reported at all.
    gaps2, _ = whitespace_analytics.competitive_white_space(
        reviews[:2] + [reviews[-1]], client_brand="Acme",
        competitor_sentiment_threshold=10.0, client_sentiment_threshold=0.0, min_volume=5,
    )
    _check("below min_volume yields no gaps", gaps2 == [], f"got {gaps2}")


def check_outlook() -> None:
    print("\n--- outlook_analytics ---")
    reviews = []
    for month, count, base_sentiment in [(7, 10, "positive"), (8, 8, "positive"),
                                           (9, 6, "neutral"), (10, 4, "negative")]:
        for _ in range(count):
            reviews.append(_review(brand="Acme", sentiment=base_sentiment, d=date(2026, month, 1)))
    trends, _ = trend_analytics.monthly_trends(reviews)
    _check("monthly_trends produced 4 points", len(trends.points) == 4, f"got {len(trends.points)}")

    summary, idx = outlook_analytics.outlook_summary(
        trends, min_points=3, window=3,
        watch_drop_pct=-5.0, monitor_drop_pct=-10.0, escalate_drop_pct=-20.0,
    )
    _check("outlook has 2 points (reviews, net_sentiment)", len(summary.points) == 2,
           f"got {len(summary.points)}")
    _check("outlook caveat mentions 'indicative'", "ndicative" in summary.caveat)
    reviews_point = next(p for p in summary.points if p.dimension == "reviews")
    _check("reviews dimension used trailing_average (4 >= min_points=3)",
           reviews_point.method == "trailing_average", f"got {reviews_point.method}")
    _check("declining review volume projects a negative trailing_delta_pct",
           reviews_point.trailing_delta_pct is not None and reviews_point.trailing_delta_pct < 0,
           f"got {reviews_point.trailing_delta_pct}")
    _check("outlook index has method per dimension", "outlook.reviews.method" in idx)

    # Insufficient data: fewer points than min_points.
    short_trends, _ = trend_analytics.monthly_trends(
        [_review(brand="Acme", sentiment="positive", d=date(2026, 11, 1))]
    )
    short_summary, _ = outlook_analytics.outlook_summary(short_trends, min_points=3)
    _check("insufficient_data method when below min_points",
           all(p.method == "insufficient_data" for p in short_summary.points))


def main() -> None:
    check_engagement_and_channel()
    check_influencer()
    check_promotion()
    check_aftersales()
    check_whitespace()
    check_outlook()
    print(f"\n{sum(_results)}/{len(_results)} checks passed")
    if not all(_results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
