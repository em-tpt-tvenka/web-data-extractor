"""Registered analysis handlers.

A handler is a kind of analysis the engine knows how to compute and render:
its metrics come from ``ReportSummaryService`` (app/reporting/analytics/),
its narrative (when it has one) from ``prompt_manager.SECTION_SPECS``, and
its PDF/PPTX/Excel output from the generators. Section *records* in the
database point at a handler by id; this registry is only what the code can
execute, never which sections are offered (that is the database).

``domain`` is the data a handler reads: ``review`` handlers read reviews /
social posts / news, ``pricing`` handlers read products / retailers. A
section can only be used in a report of its handler's domain.

``settings`` lists the per-section settings each handler honours, with the
value used when a section record does not set it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.reporting.constants import (
    PRICING_SUMMARY_TYPES,
    SECTION_AFTERSALES,
    SECTION_AVAILABILITY,
    SECTION_BRAND_COMPARISON,
    SECTION_CATEGORY,
    SECTION_CHANNEL_MIX,
    SECTION_COMPLAINT,
    SECTION_ENGAGEMENT_KPIS,
    SECTION_EXECUTIVE_SUMMARY,
    SECTION_INFLUENCER_VOICE,
    SECTION_MEDIA_VOICE,
    SECTION_OUTLOOK,
    SECTION_PRICE_COMPARISON,
    SECTION_PROMOTION,
    SECTION_RECOMMENDATIONS,
    SECTION_RISK,
    SECTION_SCORECARD,
    SECTION_SELLER_COMPARISON,
    SECTION_SENTIMENT,
    SECTION_TOPIC,
    SECTION_WHITESPACE,
)
from app.reporting.library import LIBRARY
from app.reporting.library.builder import CUSTOM_HANDLERS
from app.reporting.llm.prompt_manager import SECTION_SPECS

DOMAIN_REVIEW = "review"
DOMAIN_PRICING = "pricing"
DOMAINS = (DOMAIN_REVIEW, DOMAIN_PRICING)

# Handler that marks a catalog entry the scraped data cannot back yet: it is
# listed (with config.unsupported_reason) so reports can state the gap, but
# it renders nothing and cannot be added to a report.
HANDLER_UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class HandlerSpec:
    handler_id: str
    domain: str
    settings: dict[str, Any] = field(default_factory=dict)
    library: bool = False   # a module-library analysis (app/reporting/library)

    @property
    def has_narrative(self) -> bool:
        """True when the section gets LLM / deterministic insight text."""
        return self.library or self.handler_id in SECTION_SPECS


def _spec(handler_id: str, domain: str, **settings: Any) -> HandlerSpec:
    return HandlerSpec(handler_id, domain, settings)


# max_points: insight bullets shown under the section (PDF/PPTX).
# show_charts: include the section's charts (PDF/PPTX).
HANDLERS: dict[str, HandlerSpec] = {s.handler_id: s for s in (
    _spec(SECTION_EXECUTIVE_SUMMARY, DOMAIN_REVIEW, max_points=6),
    _spec(SECTION_SCORECARD, DOMAIN_REVIEW, show_charts=True),
    _spec(SECTION_BRAND_COMPARISON, DOMAIN_REVIEW, max_points=2, show_charts=True),
    _spec(SECTION_SENTIMENT, DOMAIN_REVIEW, max_points=3, show_charts=True),
    _spec(SECTION_CATEGORY, DOMAIN_REVIEW, max_points=2, show_charts=True),
    _spec(SECTION_TOPIC, DOMAIN_REVIEW, max_points=2, show_charts=True),
    _spec(SECTION_COMPLAINT, DOMAIN_REVIEW, max_points=2, show_charts=True),
    _spec(SECTION_RISK, DOMAIN_REVIEW, max_points=2, show_charts=True),
    _spec(SECTION_ENGAGEMENT_KPIS, DOMAIN_REVIEW),
    _spec(SECTION_CHANNEL_MIX, DOMAIN_REVIEW, show_charts=True),
    _spec(SECTION_INFLUENCER_VOICE, DOMAIN_REVIEW),
    _spec(SECTION_PROMOTION, DOMAIN_REVIEW),
    _spec(SECTION_AFTERSALES, DOMAIN_REVIEW),
    _spec(SECTION_WHITESPACE, DOMAIN_REVIEW),
    _spec(SECTION_OUTLOOK, DOMAIN_REVIEW, show_charts=True),
    _spec(SECTION_MEDIA_VOICE, DOMAIN_REVIEW, show_charts=True),
    _spec(SECTION_RECOMMENDATIONS, DOMAIN_REVIEW),
    _spec(SECTION_PRICE_COMPARISON, DOMAIN_PRICING, show_charts=True),
    _spec(SECTION_AVAILABILITY, DOMAIN_PRICING, show_charts=True),
    _spec(SECTION_SELLER_COMPARISON, DOMAIN_PRICING, show_charts=True),
)}

# Module-library analyses: each library module is its own handler.
HANDLERS.update({
    m.module_id: HandlerSpec(m.module_id, m.domain, {"max_points": 3, "show_charts": True}, library=True)
    for m in LIBRARY.values()
})
# User-built modules (+ Add module): one generic engine per domain that runs
# the section's stored definition (app/reporting/library/builder.py).
HANDLERS.update({
    h: HandlerSpec(h, domain, {"max_points": 3, "show_charts": True}, library=True)
    for domain, h in CUSTOM_HANDLERS.items()
})


def get_handler(handler_id: str | None) -> HandlerSpec | None:
    return HANDLERS.get(handler_id or "")


def is_registered(handler_id: str | None) -> bool:
    return (handler_id or "") in HANDLERS


def domain_of_summary_type(summary_type: str) -> str:
    return DOMAIN_PRICING if summary_type in PRICING_SUMMARY_TYPES else DOMAIN_REVIEW


def resolved_settings(handler_id: str, *layers: dict | None) -> dict[str, Any]:
    """The handler's default settings overlaid by each later layer (the
    section record's settings, then the report's own per-section settings)."""
    spec = get_handler(handler_id)
    out: dict[str, Any] = dict(spec.settings) if spec else {}
    for layer in layers:
        if layer:
            out.update({k: v for k, v in layer.items() if v is not None})
    return out
