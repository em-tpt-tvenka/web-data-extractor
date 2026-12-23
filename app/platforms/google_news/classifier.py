"""Relevance / Classification Engine.

Rule-based (no LLM dependency -- an LLM could only ever be an optional
future enhancement layered on top, same contract as the reporting engine's
fallback-first LLM pattern) article-type classification and relevance
scoring. Every rule is a list of generic English keywords, never a specific
brand/product/category, so the same classifier works unchanged for
electronics, FMCG, automotive, healthcare, industrial, fashion, etc."""

from __future__ import annotations

from dataclasses import dataclass

# Order matters: first matching type wins. Safety/recall and complaints are
# checked before the softer "announcement"/"general" buckets so a genuine
# recall story is never misfiled as routine coverage.
_TYPE_RULES: list[tuple[str, list[str]]] = [
    ("recall_safety", ["recall", "hazard", "unsafe", "safety warning", "defect alert",
                        "fire risk", "banned", "regulator warn"]),
    ("customer_complaint", ["complaint", "lawsuit", "class action", "faulty", "defective",
                             "malfunction", "customers report", "consumers report"]),
    ("product_launch", ["launch", "unveil", "debut", "introduces", "new model",
                         "announces new", "rolls out"]),
    ("review", ["review", "hands-on", "rating", "verdict", "tested", "our take"]),
    ("pricing", ["price cut", "discount", "offer", "deal", "price hike", "price drop"]),
    ("competitor_activity", [" vs ", "rival", "competitor", "versus"]),
    ("market_trends", ["market share", "industry trend", "forecast", "market growth",
                        "sales decline", "sales surge"]),
    ("announcement", ["partnership", "acquire", "acquisition", "merger", "investment",
                       "appoints", "ceo"]),
]

_DEFAULT_TYPE = "general_industry_news"


@dataclass
class Classification:
    article_type: str
    confidence: str  # high | medium | low
    relevance_score: float  # 0.0-1.0
    relevance_reason: str


def classify_article_type(title: str, snippet: str | None) -> str:
    hay = f"{title} {snippet or ''}".lower()
    for article_type, keywords in _TYPE_RULES:
        if any(kw in hay for kw in keywords):
            return article_type
    return _DEFAULT_TYPE


def _confidence_for(has_snippet: bool, score: float) -> str:
    if not has_snippet:
        return "low"  # metadata-only article: never over-claim confidence
    if score >= 0.6:
        return "high"
    if score >= 0.3:
        return "medium"
    return "low"


def score_relevance(title: str, snippet: str | None, query_terms: list[str]) -> tuple[float, str]:
    """Fraction of distinct query terms that actually appear in the title or
    snippet -- a simple, explainable, category-agnostic proxy for relevance.
    No term list -> everything matching the query is trivially relevant
    (score 1.0), since the query itself was built from the subject terms."""
    terms = [t.strip().lower() for t in query_terms if t and len(t.strip()) > 1]
    if not terms:
        return 1.0, "no distinct subject terms to score against"
    hay = f"{title} {snippet or ''}".lower()
    hits = [t for t in terms if t in hay]
    score = round(len(hits) / len(terms), 2)
    reason = (
        f"matched {len(hits)}/{len(terms)} subject term(s): {', '.join(hits)}"
        if hits else f"matched 0/{len(terms)} subject terms in title/snippet"
    )
    return score, reason


def classify(title: str, snippet: str | None, query_terms: list[str]) -> Classification:
    article_type = classify_article_type(title, snippet)
    score, reason = score_relevance(title, snippet, query_terms)
    confidence = _confidence_for(bool(snippet), score)
    return Classification(
        article_type=article_type, confidence=confidence,
        relevance_score=score, relevance_reason=reason,
    )
