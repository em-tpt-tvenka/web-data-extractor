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
    sentiment_analysis = "sentiment_analysis"
    pricing_intelligence = "pricing_intelligence"


class ReportType(str, Enum):
    competitive_analysis = "competitive_analysis"
    brand_health = "brand_health"
    category_overview = "category_overview"
    voice_of_customer = "voice_of_customer"
    sentiment_analysis = "sentiment_analysis"
    pricing_intelligence = "pricing_intelligence"


# Summary types that read products/retailers (price, discount, availability,
# seller) instead of reviews -- ReportSummaryService/ReportService branch on
# this set to pick a data service, default section list, and "no data"
# coverage check, rather than reviews.
PRICING_SUMMARY_TYPES = frozenset({SummaryType.pricing_intelligence.value})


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


# Analysis handler ids. These name the analysis code (metrics, prompt, PDF /
# PPTX / Excel rendering) a section can run -- see
# app/reporting/catalog/handlers.py. Which sections exist, their names,
# descriptions, grouping into modules, order and settings are NOT defined
# here: they are records in the report_modules / report_sections
# collections (app/reporting/catalog/).
SECTION_EXECUTIVE_SUMMARY = "executive_summary"
SECTION_SCORECARD = "kpi_scorecard"
SECTION_BRAND_COMPARISON = "brand_comparison"
SECTION_SENTIMENT = "sentiment_analysis"
SECTION_CATEGORY = "category_analysis"
SECTION_TOPIC = "topic_analysis"
SECTION_COMPLAINT = "complaint_analysis"
SECTION_RISK = "risk_analysis"
SECTION_ENGAGEMENT_KPIS = "engagement_kpis"
SECTION_CHANNEL_MIX = "social_channel_mix"
SECTION_INFLUENCER_VOICE = "influencer_voice"
SECTION_PROMOTION = "promotion_analysis"
SECTION_AFTERSALES = "aftersales_experience"
SECTION_WHITESPACE = "competitive_white_space"
SECTION_OUTLOOK = "next_quarter_outlook"
SECTION_MEDIA_VOICE = "media_news_coverage"
SECTION_RECOMMENDATIONS = "recommendations"
SECTION_PRICE_COMPARISON = "price_comparison"
SECTION_AVAILABILITY = "availability_analysis"
SECTION_SELLER_COMPARISON = "seller_comparison"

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
