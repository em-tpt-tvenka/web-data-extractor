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
    pricing_intelligence = "pricing_intelligence"


class ReportType(str, Enum):
    competitive_analysis = "competitive_analysis"
    brand_health = "brand_health"
    category_overview = "category_overview"
    voice_of_customer = "voice_of_customer"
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


# Each section maps to a prompt, an Excel sheet and a PDF flow.
SECTION_EXECUTIVE_SUMMARY = "executive_summary"
SECTION_SCORECARD = "kpi_scorecard"
SECTION_BRAND_COMPARISON = "brand_comparison"
SECTION_SENTIMENT = "sentiment_analysis"
SECTION_CATEGORY = "category_analysis"
SECTION_TOPIC = "topic_analysis"
SECTION_COMPLAINT = "complaint_analysis"
SECTION_RISK = "risk_analysis"

# Social/promotion/influencer/forecast sections -- metrics-tables only in this
# phase (no app.reporting.llm.prompt_manager.SECTION_SPECS entry yet), same
# pattern SECTION_SCORECARD/SECTION_TOPIC/the pricing sections already use.
SECTION_ENGAGEMENT_KPIS = "engagement_kpis"
SECTION_CHANNEL_MIX = "social_channel_mix"
SECTION_INFLUENCER_VOICE = "influencer_voice"
SECTION_PROMOTION = "promotion_analysis"
SECTION_AFTERSALES = "aftersales_experience"
SECTION_WHITESPACE = "competitive_white_space"
SECTION_OUTLOOK = "next_quarter_outlook"
SECTION_MEDIA_VOICE = "media_news_coverage"

SECTION_RECOMMENDATIONS = "recommendations"

REVIEW_SECTIONS = [
    SECTION_EXECUTIVE_SUMMARY,
    SECTION_SCORECARD,
    SECTION_BRAND_COMPARISON,
    SECTION_SENTIMENT,
    SECTION_CATEGORY,
    SECTION_TOPIC,
    SECTION_COMPLAINT,
    SECTION_RISK,
    SECTION_ENGAGEMENT_KPIS,
    SECTION_CHANNEL_MIX,
    SECTION_INFLUENCER_VOICE,
    SECTION_PROMOTION,
    SECTION_AFTERSALES,
    SECTION_WHITESPACE,
    SECTION_OUTLOOK,
    SECTION_MEDIA_VOICE,
    SECTION_RECOMMENDATIONS,
]

# Pricing/availability/seller sections -- metrics-tables only in this phase
# (no app.reporting.llm.prompt_manager.SECTION_SPECS entry yet), same pattern
# SECTION_SCORECARD already uses for a review report.
SECTION_PRICE_COMPARISON = "price_comparison"
SECTION_AVAILABILITY = "availability_analysis"
SECTION_SELLER_COMPARISON = "seller_comparison"

PRICING_SECTIONS = [
    SECTION_PRICE_COMPARISON,
    SECTION_AVAILABILITY,
    SECTION_SELLER_COMPARISON,
]

# Every section this engine can produce, across both domains -- used only by
# /reports/config-schema to advertise the full catalog. Each report's actual
# default section list is REVIEW_SECTIONS or PRICING_SECTIONS, picked by
# summary_type (see report_service.py), not this combined list.
ALL_SECTIONS = REVIEW_SECTIONS + PRICING_SECTIONS

# Sections in the reference PDF that marketplace-review data cannot support.
# They are declared unavailable with the data source each one would require.
UNSUPPORTED_SECTIONS: dict[str, str] = {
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
    SECTION_ENGAGEMENT_KPIS: "How much social engagement the brand's content is actually earning.",
    SECTION_CHANNEL_MIX: "Where the social conversation is happening, and how each channel performs.",
    SECTION_INFLUENCER_VOICE: "How much of the conversation comes from influencers and verified accounts.",
    SECTION_PROMOTION: "How reviews and sentiment respond to active promotions and campaigns.",
    SECTION_AFTERSALES: "A review-derived proxy for installation, repair, spares and warranty experience.",
    SECTION_WHITESPACE: "Themes where competitors are winning and the client brand is under-addressed.",
    SECTION_OUTLOOK: "An indicative, trailing-average projection of where the headline numbers are heading.",
    SECTION_MEDIA_VOICE: "How the press is covering the brand, and whether that coverage is favorable.",
    SECTION_RECOMMENDATIONS: "Actions ranked by priority, impact and effort.",
    SECTION_PRICE_COMPARISON: "How the same product is priced across platforms and sellers right now.",
    SECTION_AVAILABILITY: "Where a product is in stock, low, or unavailable across platforms.",
    SECTION_SELLER_COMPARISON: "Which sellers are most price-competitive within a platform.",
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
