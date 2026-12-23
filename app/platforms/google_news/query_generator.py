"""Dynamic News Query Generation Engine.

Deterministic, category-aware (never category-*restricted*) query expansion:
given whichever of brand/product/category/keywords/competitors a request
supplies, generate a handful of grouped query variants -- general coverage,
product launches, reviews/quality, customer issues, pricing/market,
competitor activity, safety/recalls -- the same way for a washing machine, a
pressure cooker, a car or a shampoo. No LLM call is ever required; an LLM
could only ever be an optional future *enhancement* layered on top of this,
never a dependency (see the reporting engine's own fallback-first LLM
pattern for precedent).

Duplicate queries are eliminated case-insensitively, ``max_queries`` bounds
the total (never hundreds of queries per job), and ``priority`` fixes
execution/prioritization order -- general coverage always first.
"""

from __future__ import annotations

from dataclasses import dataclass

# (query suffix, priority) -- generic English terms, not tied to any
# industry, so the same group reads sensibly for electronics, FMCG,
# automotive, healthcare, industrial, fashion, etc.
_GROUP_SUFFIX: dict[str, tuple[str, int]] = {
    "launch": ("launch OR unveil OR new model OR announcement", 1),
    "review": ("review OR rating OR hands-on", 2),
    "complaint": ("complaint OR issue OR defect OR fault OR problem", 3),
    "pricing": ("price OR discount OR deal OR offer", 4),
    "recall": ("recall OR safety OR hazard OR warning", 5),
}

_DEPTH_GROUPS: dict[str, list[str]] = {
    "basic": ["launch", "review"],
    "standard": ["launch", "review", "complaint", "pricing"],
    "deep": ["launch", "review", "complaint", "pricing", "recall", "competitor"],
}

VALID_DEPTHS = tuple(_DEPTH_GROUPS)


@dataclass(frozen=True)
class QueryVariant:
    query: str
    group: str  # general | launch | review | complaint | pricing | recall | competitor
    priority: int
    competitor: str | None = None


def _subject(brand: str | None, product: str | None, category: str | None,
             keywords: list[str] | None) -> str:
    parts = [p.strip() for p in (brand, product, category) if p and p.strip()]
    parts.extend(k.strip() for k in (keywords or []) if k and k.strip())
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        key = p.lower()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return " ".join(out)


def generate_queries(
    *,
    brand: str | None = None,
    product: str | None = None,
    category: str | None = None,
    keywords: list[str] | None = None,
    competitors: list[str] | None = None,
    depth: str = "standard",
    max_queries: int = 8,
) -> list[QueryVariant]:
    """Build a deduplicated, prioritized, bounded list of query variants.

    Returns ``[]`` only when no subject terms exist at all (nothing to
    search for) -- callers should treat that as "no query terms", same
    contract the single-query adapter had before."""
    subject = _subject(brand, product, category, keywords)
    if not subject:
        return []

    depth = depth if depth in _DEPTH_GROUPS else "standard"
    groups = _DEPTH_GROUPS[depth]
    max_queries = max(1, max_queries)

    seen_queries: set[str] = set()
    variants: list[QueryVariant] = []

    def add(query: str, group: str, priority: int, competitor: str | None = None) -> None:
        key = " ".join(query.lower().split())
        if not key or key in seen_queries:
            return
        seen_queries.add(key)
        variants.append(QueryVariant(query=query.strip(), group=group,
                                      priority=priority, competitor=competitor))

    add(subject, "general", 0)
    for group in groups:
        if group == "competitor":
            continue
        suffix, priority = _GROUP_SUFFIX[group]
        add(f"{subject} {suffix}", group, priority)

    if "competitor" in groups:
        for idx, competitor in enumerate(competitors or []):
            competitor = (competitor or "").strip()
            if not competitor:
                continue
            add(f"{subject} vs {competitor}", "competitor", 6 + idx, competitor=competitor)

    variants.sort(key=lambda v: v.priority)
    return variants[:max_queries]
