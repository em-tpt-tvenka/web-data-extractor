from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.reporting.constants import (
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
    SECTION_SELLER_COMPARISON,
    SECTION_SENTIMENT,
    SECTION_TOPIC,
    SECTION_WHITESPACE,
)
from app.reporting.schemas.report_insight import RecommendationsOut, SectionInsightOut
from app.reporting.schemas.report_summary import ReportSummary

_GENERIC_TEMPLATE = "generic_metrics_section.txt"

# One-sentence task description per generic (metrics-only) section, read into
# the LLM prompt's "section_task" field. Section names/order/descriptions now
# live in the report_modules/report_sections catalog (app/reporting/catalog/)
# rather than in constants.py; these match the descriptions seeded for the
# same handler ids in app/reporting/catalog/migrations.py's _SECTIONS_0001.
_GENERIC_SECTION_TASK: dict[str, str] = {
    SECTION_TOPIC: "Which themes drive conversation, so effort can be pointed at what "
                   "customers actually discuss.",
    SECTION_ENGAGEMENT_KPIS: "How much social engagement the brand's content is actually earning.",
    SECTION_CHANNEL_MIX: "Where the social conversation is happening, and how each channel performs.",
    SECTION_INFLUENCER_VOICE: "How much of the conversation comes from influencers and verified accounts.",
    SECTION_PROMOTION: "How reviews and sentiment respond to active promotions and campaigns.",
    SECTION_AFTERSALES: "A review-derived proxy for installation, repair, spares and warranty experience.",
    SECTION_WHITESPACE: "Themes where competitors are winning and the client brand is under-addressed.",
    SECTION_OUTLOOK: "An indicative, trailing-average projection of where the headline numbers are heading.",
    SECTION_MEDIA_VOICE: "How the press is covering the brand, and whether that coverage is favorable.",
    SECTION_PRICE_COMPARISON: "How the same product is priced across platforms and sellers right now.",
    SECTION_AVAILABILITY: "Where a product is in stock, low, or unavailable across platforms.",
    SECTION_SELLER_COMPARISON: "Which sellers are most price-competitive within a platform.",
}

# Sections rendered from metrics only until now (no SECTION_SPECS entry) --
# each maps to the ReportSummary field holding its metrics, so build_context's
# generic branch and the deterministic fallback can both read it without a
# bespoke per-section accessor. SECTION_SCORECARD is intentionally left out:
# it is a pure KPI-tile grid with no natural narrative, same as the reference
# report's own scorecard.
SECTION_SUMMARY_FIELD: dict[str, str] = {
    SECTION_TOPIC: "topic_summary",
    SECTION_ENGAGEMENT_KPIS: "engagement_summary",
    SECTION_CHANNEL_MIX: "channel_summary",
    SECTION_INFLUENCER_VOICE: "influencer_summary",
    SECTION_PROMOTION: "promotion_summary",
    SECTION_AFTERSALES: "aftersales_summary",
    SECTION_WHITESPACE: "whitespace_summary",
    SECTION_OUTLOOK: "outlook_summary",
    SECTION_MEDIA_VOICE: "media_summary",
    SECTION_PRICE_COMPARISON: "pricing_summary",
    SECTION_AVAILABILITY: "availability_summary",
    SECTION_SELLER_COMPARISON: "seller_summary",
}

# metric_index prefix each generic section may cite -- mirrors each
# analytics module's own documented prefix (see report_metrics.py docstrings).
_GENERIC_SECTION_PREFIXES: dict[str, tuple[str, ...]] = {
    SECTION_TOPIC: ("topic.",),
    SECTION_ENGAGEMENT_KPIS: ("engagement.",),
    SECTION_CHANNEL_MIX: ("channel.",),
    SECTION_INFLUENCER_VOICE: ("influencer.",),
    SECTION_PROMOTION: ("promotion.",),
    SECTION_AFTERSALES: ("aftersales.",),
    SECTION_WHITESPACE: ("whitespace.",),
    SECTION_OUTLOOK: ("outlook.",),
    SECTION_MEDIA_VOICE: ("media.",),
    SECTION_PRICE_COMPARISON: ("pricing.",),
    SECTION_AVAILABILITY: ("availability.",),
    SECTION_SELLER_COMPARISON: ("seller.",),
}

_PROMPT_DIR = Path(__file__).resolve().parents[1] / "prompts"

# Prepended to every section prompt (render(), below). Encodes the
# non-negotiable analyst principles every section must follow regardless of
# which section it is, so they live in one place instead of being repeated
# (and drifting) across the per-section template files.
_ANALYST_SYSTEM_PRINCIPLES = """\
You are a senior competitive-intelligence and voice-of-customer analyst \
writing one section of a professional market-research report for senior \
business leaders, product, marketing and customer-experience teams. You are \
not a basic review summarizer: identify meaningful patterns, compare \
competitors objectively, and explain the business implication of what you find.

NON-NEGOTIABLE PRINCIPLES
- CONTEXT below is the only source of truth. Never use outside product \
knowledge and never invent prices, specifications, ratings, review counts, \
competitor performance, demographics, sales figures or market-wide claims that \
are not present in CONTEXT.
- Every statement you write is one of: an observed fact stated directly in \
CONTEXT, a calculated metric already computed in CONTEXT (never recompute a \
metric differently from how CONTEXT defines it), an analytical interpretation \
of a pattern, or a business recommendation. Never present an interpretation or \
recommendation as a verified fact.
- State sample-size caveats where a volume is small: a finding backed by very \
few reviews is a directional observation, not a statistically reliable pattern.
- Never favor one brand, product or retailer over another; apply the same \
analytical bar to all of them. A retailer's delivery, fulfillment or seller \
problem is not automatically the product manufacturer's fault, and vice versa \
- attribute only what CONTEXT actually supports.
- Do not infer causation from correlation (for example, a promotion or product \
update causing a sentiment shift) unless CONTEXT itself states that link.
- Do not promise a specific revenue or financial outcome unless CONTEXT \
supports a defensible calculation.
- Write at an executive, evidence-driven level: concise, no filler, no \
repeating the same metric across points without adding new interpretation.
- If CONTEXT includes a "guidance" block, it describes HOW to structure and \
frame this section (methodology, KPI definitions, emphasis) and is never a \
source of facts: never copy a number, example or claim from "guidance" into \
your output -- every figure still comes only from the metrics/evidence \
elsewhere in CONTEXT.
"""

# section -> (template filename, response model)
SECTION_SPECS: dict[str, tuple[str, Any]] = {
    SECTION_EXECUTIVE_SUMMARY: ("executive_summary.txt", SectionInsightOut),
    SECTION_BRAND_COMPARISON: ("brand_comparison.txt", SectionInsightOut),
    SECTION_SENTIMENT: ("sentiment_analysis.txt", SectionInsightOut),
    SECTION_CATEGORY: ("category_analysis.txt", SectionInsightOut),
    SECTION_COMPLAINT: ("complaint_analysis.txt", SectionInsightOut),
    SECTION_RISK: ("risk_analysis.txt", SectionInsightOut),
    SECTION_RECOMMENDATIONS: ("recommendation_generation.txt", RecommendationsOut),
    # Previously metrics-table-only -- share one generic template/response
    # model (SECTION_SUMMARY_FIELD above says which summary field each reads).
    **{section: (_GENERIC_TEMPLATE, SectionInsightOut) for section in SECTION_SUMMARY_FIELD},
}


def _evidence_for(summary: ReportSummary, section: str, limit: int = 6) -> list[dict]:
    refs = [e for e in summary.evidence if e.section == section]
    if len(refs) < limit:
        refs += [e for e in summary.evidence if e.section != section]
    out = []
    for e in refs[:limit]:
        out.append({"evidence_id": e.review_id, "brand": e.brand,
                    "rating": e.rating, "sentiment": e.sentiment, "text": e.snippet})
    return out


def build_context(
    section: str, summary: ReportSummary, *, prior_insights: list[dict] | None = None,
    guidance_context: dict | None = None,
) -> dict[str, Any]:
    """Tailored, compact metric context for one section. ``prior_insights``
    (validated findings from sections already generated this run) is only
    consumed by the executive-summary branch, which runs last precisely so
    it can ground itself in them rather than in unverified raw metrics.
    ``guidance_context`` (optional) is how-to-report guidance, never a source
    of facts -- see _ANALYST_SYSTEM_PRINCIPLES."""
    s = summary
    base: dict[str, Any] = {
        "report_filters": s.filters.model_dump(),
        "data_coverage": s.data_coverage.model_dump(),
        "evidence": _evidence_for(summary, section),
    }
    if guidance_context:
        base["guidance"] = guidance_context
    if section == SECTION_EXECUTIVE_SUMMARY:
        base.update({
            "sentiment": s.sentiment_summary.model_dump(),
            "top_brands": [b.model_dump() for b in s.brand_metrics[:6]],
            "top_complaints": [c.model_dump() for c in s.complaint_summary[:6]],
            "top_risks": [r.model_dump() for r in s.risk_summary[:5]],
            "trend": s.monthly_trends.model_dump(),
            "competitive_insights": [c.model_dump() for c in s.competitive_insights],
        })
        if prior_insights:
            # Generated and validated after every other section, so the
            # executive summary can be grounded in what was actually found
            # (and already metric/evidence-checked) rather than re-deriving
            # its own view of the same raw numbers from scratch.
            base["validated_section_findings"] = [
                {"section": i.get("section"), "title": i.get("title"),
                 "observation": i.get("observation"),
                 "business_implication": i.get("business_implication")}
                for i in prior_insights if i.get("validation_status") == "validated"
            ]
    elif section == SECTION_BRAND_COMPARISON:
        base.update({
            "brands": [b.model_dump() for b in s.brand_metrics],
            "competitive_insights": [c.model_dump() for c in s.competitive_insights],
        })
    elif section == SECTION_SENTIMENT:
        base.update({
            "sentiment": s.sentiment_summary.model_dump(),
            "platforms": [p.model_dump() for p in s.platform_summary],
            "trend": s.monthly_trends.model_dump(),
        })
    elif section == SECTION_CATEGORY:
        base.update({
            "topics": [t.model_dump() for t in s.topic_summary[:12]],
            "top_products": [p.model_dump() for p in s.product_summary[:10]],
        })
    elif section == SECTION_COMPLAINT:
        base.update({
            "complaints": [c.model_dump() for c in s.complaint_summary],
            "sentiment": s.sentiment_summary.model_dump(),
        })
    elif section == SECTION_RISK:
        base.update({
            "risks": [r.model_dump() for r in s.risk_summary[:10]],
            "risk_rule": "escalate = volume>=min AND negative_share>=threshold AND QoQ_growth>=threshold",
        })
    elif section == SECTION_RECOMMENDATIONS:
        base.update({
            "sentiment": s.sentiment_summary.model_dump(),
            "top_complaints": [c.model_dump() for c in s.complaint_summary[:6]],
            "top_risks": [r.model_dump() for r in s.risk_summary[:5]],
            "brand_gaps": [b.model_dump() for b in s.brand_metrics[:6]],
            "topics": [t.model_dump() for t in s.topic_summary[:8]],
        })
    elif section in SECTION_SUMMARY_FIELD:
        value = getattr(s, SECTION_SUMMARY_FIELD[section])
        dumped = (value.model_dump() if hasattr(value, "model_dump")
                  else [v.model_dump() for v in value])
        base["section_metrics"] = dumped
        base["section_title"] = section.replace("_", " ").title()
        base["section_task"] = _GENERIC_SECTION_TASK.get(section, "")

    # The exact metric ids this section may cite.
    base["available_metric_ids"] = _section_metric_ids(section, summary)
    return base


def _section_metric_ids(section: str, summary: ReportSummary) -> list[str]:
    keys = list(summary.metric_index.keys())
    prefixes = {
        SECTION_EXECUTIVE_SUMMARY: ("sentiment.", "brand.", "complaint.", "risk.", "trend.", "coverage."),
        SECTION_BRAND_COMPARISON: ("brand.", "sentiment."),
        SECTION_SENTIMENT: ("sentiment.", "platform.", "trend."),
        SECTION_CATEGORY: ("topic.", "product.", "coverage."),
        SECTION_COMPLAINT: ("complaint.", "sentiment."),
        SECTION_RISK: ("risk.",),
        SECTION_RECOMMENDATIONS: ("sentiment.", "complaint.", "risk.", "brand.", "topic."),
        **_GENERIC_SECTION_PREFIXES,
    }.get(section, tuple())
    return [k for k in keys if k.startswith(prefixes)] if prefixes else keys


def render_library(analysis_prompt: str, context: dict[str, Any], response_schema: dict) -> str:
    """Prompt for a module-library section: the module's own analysis
    instructions over its computed result (app/reporting/library)."""
    return (
        f"{_ANALYST_SYSTEM_PRINCIPLES}\n"
        f"TASK\n{analysis_prompt}\n\n"
        "Write a one-sentence headline and 2-4 points. Every number you state must come from "
        "CONTEXT (kpis / table). Put the ids of the metrics each point rests on, taken only from "
        "available_metric_ids, in supporting_metric_ids; leave supporting_evidence_ids empty.\n\n"
        f"CONTEXT\n{json.dumps(context, indent=2, default=str)}\n\n"
        f"Respond with JSON only, matching this schema:\n{json.dumps(response_schema, indent=2, default=str)}\n"
    )


def render(section: str, context: dict[str, Any], response_schema: dict) -> str:
    template_file, _ = SECTION_SPECS[section]
    template = (_PROMPT_DIR / template_file).read_text(encoding="utf-8")
    # section_title/section_task are only referenced by the shared generic
    # template; harmless no-ops for the bespoke per-section templates, which
    # don't mention those placeholders.
    body = template.format(
        context_json=json.dumps(context, indent=2, default=str),
        schema_json=json.dumps(response_schema, indent=2, default=str),
        section_title=context.get("section_title", section.replace("_", " ").title()),
        section_task=context.get("section_task", ""),
    )
    return f"{_ANALYST_SYSTEM_PRINCIPLES}\n{body}"
