"""Enumerations and canonical names shared across the reporting engine."""

from __future__ import annotations

from enum import Enum


class ReportStatus(str, Enum):
    """Lifecycle of a report-generation job (mirrors the spec's status list)."""

    pending = "PENDING"
    data_processing = "DATA_PROCESSING"
    analytics_running = "ANALYTICS_RUNNING"
    summary_saved = "SUMMARY_SAVED"
    llm_generating = "LLM_GENERATING"
    validating = "VALIDATING"
    generating_files = "GENERATING_FILES"
    completed = "COMPLETED"
    failed = "FAILED"
    partially_completed = "PARTIALLY_COMPLETED"


class SummaryType(str, Enum):
    competitive_analysis = "competitive_analysis"
    brand_health = "brand_health"
    category_overview = "category_overview"
    voice_of_customer = "voice_of_customer"


class ReportType(str, Enum):
    competitive_analysis = "competitive_analysis"
    brand_health = "brand_health"
    category_overview = "category_overview"
    voice_of_customer = "voice_of_customer"


class Sentiment(str, Enum):
    positive = "positive"
    negative = "negative"
    neutral = "neutral"
    mixed = "mixed"
    unclassified = "unclassified"


class OutputFormat(str, Enum):
    pdf = "pdf"
    xlsx = "xlsx"
    pptx = "pptx"


class ArtifactStatus(str, Enum):
    available = "available"
    missing = "missing"
    failed = "failed"


# Each section maps to a prompt, an Excel sheet and a PDF flow.
SECTION_EXECUTIVE_SUMMARY = "executive_summary"
SECTION_SCORECARD = "kpi_scorecard"
SECTION_BRAND_COMPARISON = "brand_comparison"
SECTION_SENTIMENT = "sentiment_analysis"
SECTION_CATEGORY = "category_analysis"
SECTION_TOPIC = "topic_analysis"
SECTION_COMPLAINT = "complaint_analysis"
SECTION_RISK = "risk_analysis"
SECTION_RECOMMENDATIONS = "recommendations"

ALL_SECTIONS = [
    SECTION_EXECUTIVE_SUMMARY,
    SECTION_SCORECARD,
    SECTION_BRAND_COMPARISON,
    SECTION_SENTIMENT,
    SECTION_CATEGORY,
    SECTION_TOPIC,
    SECTION_COMPLAINT,
    SECTION_RISK,
    SECTION_RECOMMENDATIONS,
]

# Sections in the reference PDF that marketplace-review data cannot support.
# They are declared unavailable with the data source each one would require.
UNSUPPORTED_SECTIONS: dict[str, str] = {
    "social_channel_mix": "social listening feed (X, Instagram, YouTube, Facebook, Reddit, Forums)",
    "engagement_kpis": "social engagement metrics (likes, shares, views, reach)",
    "influencer_voice": "influencer / creator tracking feed",
    "media_news_coverage": "news & trade-media monitoring feed",
    "share_of_voice_social": "cross-channel social mention volume (reviews are not social mentions)",
}

# Design-system palette from the reference report's appendix (page 27).
PALETTE = {
    "coral": "#FC6A52",
    "orange": "#F48C39",
    "yellow": "#FBBA2D",  # motif only, not used for sentiment
    "green": "#7CBE3D",
    "blue": "#55ABD6",
    "purple": "#A854E1",
    "ink": "#1F2430",
    "neutral": "#B8BEC9",
    "white": "#FFFFFF",
    # Document-chrome neutrals (text/tables/callouts/footer) -- not part of
    # the 6-hue categorical set above, so kept distinct from it.
    "ink_muted": "#6B7280",
    "border": "#D7DCE3",
    "surface": "#F3F4F6",
}

# One fixed, hand-written sentence per section -- the reference report's
# "What it tells the client:" line under every section header. Structural,
# not LLM-generated, same as ALL_SECTIONS itself.
SECTION_INTROS: dict[str, str] = {
    SECTION_EXECUTIVE_SUMMARY: "The headline things that changed this period and what to do about each.",
    SECTION_SCORECARD: "Where the client stands on the headline KPIs, and which way each is moving.",
    SECTION_BRAND_COMPARISON: "Who is being talked about most, and whether that talk is good or bad.",
    SECTION_SENTIMENT: "The trend behind the headline numbers, so one-off spikes aren't mistaken for shifts.",
    SECTION_CATEGORY: "Which themes drive conversation, so effort can be pointed at what customers actually discuss.",
    SECTION_TOPIC: "Which themes drive conversation, so effort can be pointed at what customers actually discuss.",
    SECTION_COMPLAINT: "Which service or product failures cost the most goodwill.",
    SECTION_RISK: "Negative themes growing fast enough to become a reputation issue if left alone.",
    SECTION_RECOMMENDATIONS: "Actions ranked by priority, impact and effort.",
}

SENTIMENT_COLORS = {
    Sentiment.positive.value: PALETTE["blue"],
    Sentiment.negative.value: PALETTE["coral"],
    Sentiment.neutral.value: PALETTE["neutral"],
    Sentiment.mixed.value: PALETTE["purple"],
}

BRAND_SERIES_COLORS = [
    PALETTE["coral"], PALETTE["blue"], PALETTE["green"],
    PALETTE["purple"], PALETTE["orange"], PALETTE["ink"], PALETTE["yellow"],
]
