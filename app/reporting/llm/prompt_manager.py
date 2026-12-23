from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.reporting.constants import (
    SECTION_BRAND_COMPARISON,
    SECTION_CATEGORY,
    SECTION_COMPLAINT,
    SECTION_EXECUTIVE_SUMMARY,
    SECTION_RECOMMENDATIONS,
    SECTION_RISK,
    SECTION_SENTIMENT,
)
from app.reporting.schemas.report_insight import RecommendationsOut, SectionInsightOut
from app.reporting.schemas.report_summary import ReportSummary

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


def build_context(section: str, summary: ReportSummary) -> dict[str, Any]:
    """Tailored, compact metric context for one section."""
    s = summary
    base: dict[str, Any] = {
        "report_filters": s.filters.model_dump(),
        "data_coverage": s.data_coverage.model_dump(),
        "evidence": _evidence_for(summary, section),
    }
    if section == SECTION_EXECUTIVE_SUMMARY:
        base.update({
            "sentiment": s.sentiment_summary.model_dump(),
            "top_brands": [b.model_dump() for b in s.brand_metrics[:6]],
            "top_complaints": [c.model_dump() for c in s.complaint_summary[:6]],
            "top_risks": [r.model_dump() for r in s.risk_summary[:5]],
            "trend": s.monthly_trends.model_dump(),
            "competitive_insights": [c.model_dump() for c in s.competitive_insights],
        })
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
    body = template.format(
        context_json=json.dumps(context, indent=2, default=str),
        schema_json=json.dumps(response_schema, indent=2, default=str),
    )
    return f"{_ANALYST_SYSTEM_PRINCIPLES}\n{body}"
