"""Typed metric blocks produced by the analytics engine and stored inside a
``report_summaries`` document. Every block permits ``extra`` so analytics can
attach platform-specific detail without a schema change."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

_cfg = ConfigDict(extra="allow")


class DataCoverage(BaseModel):
    model_config = _cfg
    total_products: int = 0
    total_reviews: int = 0
    unique_reviews: int = 0
    duplicate_reviews: int = 0
    platforms: int = 0
    brands: int = 0
    categories: int = 0
    reviews_with_rating: int = 0
    reviews_with_text: int = 0
    reviews_with_date: int = 0
    date_min: str | None = None
    date_max: str | None = None


class DataQuality(BaseModel):
    model_config = _cfg
    classified_reviews: int = 0
    unclassified_reviews: int = 0
    missing_rating_pct: float = 0.0
    missing_text_pct: float = 0.0
    missing_date_pct: float = 0.0
    missing_brand_pct: float = 0.0
    missing_category_pct: float = 0.0
    notes: list[str] = Field(default_factory=list)


class SentimentSummary(BaseModel):
    model_config = _cfg
    positive: int = 0
    negative: int = 0
    neutral: int = 0
    mixed: int = 0
    unclassified: int = 0
    classified: int = 0
    positive_pct: float = 0.0
    negative_pct: float = 0.0
    neutral_pct: float = 0.0
    mixed_pct: float = 0.0
    net_sentiment: float = 0.0
    average_rating: float | None = None


class BrandMetric(BaseModel):
    model_config = _cfg
    brand: str
    mentions: int = 0
    share_of_voice_pct: float = 0.0
    net_sentiment: float = 0.0
    positive_pct: float = 0.0
    negative_pct: float = 0.0
    average_rating: float | None = None
    top_themes: list[dict] = Field(default_factory=list)


class TopicMetric(BaseModel):
    model_config = _cfg
    theme: str
    category: str
    mentions: int = 0
    share_pct: float = 0.0
    positive: int = 0
    negative: int = 0
    neutral: int = 0
    mixed: int = 0
    net_sentiment: float = 0.0
    dominant_sentiment: str = "neutral"


class ComplaintMetric(BaseModel):
    model_config = _cfg
    category: str
    count: int = 0
    share_of_complaints_pct: float = 0.0


class RiskItem(BaseModel):
    model_config = _cfg
    theme: str
    category: str
    volume: int = 0
    negative_share_pct: float = 0.0
    growth_qoq_pct: float | None = None
    zone: str = "watch"  # watch | monitor | escalate
    rule_triggered: bool = False
    rationale: str = ""


class PlatformMetric(BaseModel):
    model_config = _cfg
    platform: str
    reviews: int = 0
    net_sentiment: float = 0.0
    positive_pct: float = 0.0
    negative_pct: float = 0.0
    average_rating: float | None = None


class ProductMetric(BaseModel):
    model_config = _cfg
    product_id: str
    platform: str
    product_name: str | None = None
    brand: str | None = None
    reviews: int = 0
    net_sentiment: float = 0.0
    average_rating: float | None = None


class TrendPoint(BaseModel):
    model_config = _cfg
    period: str          # e.g. "2026-07" or "2026-Q3"
    reviews: int = 0
    net_sentiment: float = 0.0
    average_rating: float | None = None


class TrendSummary(BaseModel):
    model_config = _cfg
    granularity: str = "monthly"
    points: list[TrendPoint] = Field(default_factory=list)
    mom_growth_pct: float | None = None
    qoq_growth_pct: float | None = None
    note: str | None = None


class CompetitiveInsight(BaseModel):
    model_config = _cfg
    dimension: str       # e.g. "net_sentiment", "share_of_voice"
    leader: str | None = None
    laggard: str | None = None
    detail: str = ""


class PricingMetric(BaseModel):
    """One grouped product's price spread across platforms/sellers at the
    time the summary was built (point-in-time, not a time series -- no
    price-history collection exists yet)."""
    model_config = _cfg
    group_key: str               # canonical_product_id, or the (brand, model_number) fallback
    product_name: str | None = None
    brand: str | None = None
    listing_count: int = 0
    min_price: float | None = None
    max_price: float | None = None
    price_spread_pct: float | None = None  # (max - min) / min, None when listing_count < 2
    cheapest_platform: str | None = None
    cheapest_seller: str | None = None
    most_expensive_platform: str | None = None
    average_discount_pct: float | None = None
    currency: str | None = None


class AvailabilityMetric(BaseModel):
    model_config = _cfg
    platform: str
    in_stock: int = 0
    out_of_stock: int = 0
    partially_available: int = 0
    unknown: int = 0
    in_stock_pct: float = 0.0


class SellerMetric(BaseModel):
    model_config = _cfg
    seller: str
    platform: str
    listing_count: int = 0
    average_price: float | None = None
    price_competitiveness_pct: float | None = None  # vs. the group average; negative = cheaper
    seller_rating: float | None = None


class EngagementSummary(BaseModel):
    """Aggregate social engagement across instagram_posts/twitter_posts/
    youtube_videos -- metric_index prefix "engagement.*"."""
    model_config = _cfg
    total_posts: int = 0
    total_likes: int = 0
    total_comments: int = 0
    total_shares: int = 0
    total_views: int = 0
    average_engagement_per_post: float = 0.0
    engagement_rate_pct: float | None = None  # (likes+comments+shares) / views, when views known


class ChannelMetric(BaseModel):
    """One social platform's channel mix -- metric_index prefix
    "channel.{platform}.*"."""
    model_config = _cfg
    platform: str
    posts: int = 0
    share_of_posts_pct: float = 0.0
    likes: int = 0
    comments: int = 0
    shares: int = 0
    net_sentiment: float = 0.0
    average_engagement_per_post: float = 0.0


class InfluencerMetric(BaseModel):
    """One influencer tier's reach/sentiment -- rolled up into
    InfluencerSummary.by_tier. metric_index prefix "influencer.*"."""
    model_config = _cfg
    tier: str  # nano | micro | mid | macro | mega | unknown
    posts: int = 0
    total_followers: int = 0
    net_sentiment: float = 0.0


class InfluencerSummary(BaseModel):
    model_config = _cfg
    influencer_posts: int = 0
    influencer_share_pct: float = 0.0
    verified_posts: int = 0
    verified_share_pct: float = 0.0
    by_tier: list[InfluencerMetric] = Field(default_factory=list)


class PromotionMetric(BaseModel):
    """One promotion/campaign type observed on scraped products --
    metric_index prefix "promotion.{type}.*"."""
    model_config = _cfg
    promotion_type: str
    product_count: int = 0
    review_count: int = 0
    average_discount_pct: float | None = None
    net_sentiment: float = 0.0


class AfterSalesMetric(BaseModel):
    """Proxy for after-sales experience, derived from the existing review
    taxonomy's "After-sales" theme (installation/repair/spares/warranty).
    Never real returns/RMA data -- always labeled as such."""
    model_config = _cfg
    category: str  # installation | repair | spares | warranty | other
    mentions: int = 0
    negative_share_pct: float = 0.0
    net_sentiment: float = 0.0
    is_proxy_metric: bool = True
    proxy_note: str = (
        "Derived from review text mentioning after-sales themes "
        "(installation/repair/spares/warranty); not sourced from real "
        "returns, RMA, or service-ticket data."
    )


class WhiteSpaceGap(BaseModel):
    """One brand x theme cross-tab cell flagged as competitive white space
    (a theme the client brand under-addresses relative to competitors) --
    metric_index prefix "whitespace.*"."""
    model_config = _cfg
    theme: str
    category: str
    client_brand: str
    client_mentions: int = 0
    client_net_sentiment: float = 0.0
    competitor_mentions: int = 0
    competitor_net_sentiment: float = 0.0
    gap_score: float = 0.0
    rationale: str = ""


class OutlookPoint(BaseModel):
    """One trailing-average-of-deltas projection point. Indicative only --
    not a statistical regression or forecast model."""
    model_config = _cfg
    dimension: str  # e.g. "net_sentiment", "reviews"
    period: str | None = None  # next projected period label, when derivable
    projected_value: float | None = None
    trailing_delta_pct: float | None = None
    method: str = "trailing_average"  # trailing_average | insufficient_data
    zone: str = "stable"  # stable | watch | monitor | escalate
    note: str = ""


class OutlookSummary(BaseModel):
    model_config = _cfg
    points: list[OutlookPoint] = Field(default_factory=list)
    caveat: str = (
        "Indicative only: a trailing average of recent period-over-period "
        "changes, not a statistical forecast or regression model."
    )


class MediaSourceMetric(BaseModel):
    """One news publication's share of coverage -- rolled up into
    MediaVoiceSummary.by_source. metric_index prefix "media.*"."""
    model_config = _cfg
    source_name: str
    mentions: int = 0
    share_of_mentions_pct: float = 0.0
    net_sentiment: float = 0.0


class ArticleTypeMetric(BaseModel):
    """One News Intelligence article-type bucket (launch/review/complaint/
    recall/pricing/competitor/market_trends/announcement/general) --
    metric_index prefix "media.*"."""
    model_config = _cfg
    article_type: str
    count: int = 0
    share_pct: float = 0.0


class MediaVoiceSummary(BaseModel):
    """News Intelligence coverage volume, sentiment split, per-source and
    per-article-type breakdown -- metric_index prefix "media.*". Sourced
    from whichever providers actually ran for each job (see
    ``providers_used``/``coverage_note`` -- never a claim of complete
    internet news coverage)."""
    model_config = _cfg
    total_mentions: int = 0
    net_sentiment: float = 0.0
    positive_pct: float = 0.0
    negative_pct: float = 0.0
    top_keyword: str | None = None
    top_keyword_mentions: int = 0
    by_source: list[MediaSourceMetric] = Field(default_factory=list)
    by_article_type: list[ArticleTypeMetric] = Field(default_factory=list)
    by_country: dict[str, int] = Field(default_factory=dict)
    providers_used: list[str] = Field(default_factory=list)
    relevant_pct: float = 0.0
    coverage_note: str = (
        "Coverage reflects only the providers that ran for the underlying "
        "extraction jobs; this is not a claim of complete internet news "
        "coverage."
    )
