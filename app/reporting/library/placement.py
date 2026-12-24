"""Where a user-built module belongs, and whether it is an analysis at all.

Two questions are answered here for ``+ Add module`` (and for its "Add
section" follow-up):

* ``is_analysis_topic`` -- is the typed module / section about something a
  market-research report can analyse (a product attribute, a customer-
  experience theme, price, availability, engagement...)? A person's name or
  random text is not, and is rejected as an "incorrect module / section".
  A fixed topic vocabulary decides first; only text it does not recognise is
  put to the configured LLM (when there is one).
* ``best_category`` -- which existing report category (UI: "section") a new
  module fits best, by word overlap with the category's name, description and
  the modules already in it. None when nothing is related enough: the user is
  then asked to add a new section for it.

Pure functions apart from the LLM call, so the catalog migration can reuse
them without importing the service layer.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from app.core.logging import get_logger
from app.reporting.library.builder import _GROUP_WORDS, _PRICING_METRIC_WORDS, _STOPWORDS, _SYNONYMS

_log = get_logger("reporting.library.placement")

# Words that say nothing about the subject on their own ("navatha analysis"
# is still not an analysis topic). Also: words that only ask for a
# comparison/breakdown ("compared by platform", as the UI's own hint text
# suggests typing) rather than naming one -- without this, "compared"
# stems to the same 5 letters as "comparison" (_stem truncates at 5 chars),
# which collides with the literal word "comparison" in both the
# brand_comparison section's name and the "competition" theme's word list.
# Before this exclusion, a module's own grouping request (e.g. "...compared
# by platform" on a module with nothing to do with brand comparison) could
# make it score against -- and silently get placed into -- an unrelated
# category, purely from that boilerplate phrase.
_GENERIC = set("""
analysis analyse analyze analyzing analysing analytics analytic module modules report reports reporting
section sections insight insights data metric metrics dashboard summary overview study research
new my our custom test testing sample demo example misc miscellaneous other others general stuff thing
things item items hello hi name names
compare compares compared comparing comparison comparisons versus vs
""".split())

# Subjects a review / pricing report can analyse, beyond the builder's own
# synonym and dimension vocabularies.
_CORE_TOPICS = set("""
sentiment complaint complaints praise rating ratings review reviews feedback opinion experience satisfaction
nps loyalty retention churn repurchase trust recommendation recommendations risk crisis reputation
brand brands competitor competitors competitive competition comparison benchmark market share segment
product products feature features quality defect defects reliability durability performance usability
battery heat sound display screen camera warranty service support installation repair spare
price pricing cost discount offer deal promotion promotions campaign campaigns coupon sale sales revenue
margin profit profitability availability stock inventory assortment listing listings seller sellers
delivery shipping logistics packaging unboxing return returns refund replacement exchange
engagement reach impressions views likes shares followers influencer influencers social channel channels
audience demographic demographics geography region regions country countries location
trend trends emerging seasonality forecast outlook growth
topic topics theme themes keyword keywords category categories search visibility content compliance
buy box journey funnel touchpoint conversion awareness voice mention mentions media news coverage
size fit comfort design colour color style material taste smell noise software app connectivity
value money worth expensive cheap premium budget fake counterfeit authenticity genuine
weather climate rain humidity season seasonal environment environmental sustainability eco recycling
safety hazard health hygiene allergy festival festive occasion gift gifting holiday
""".split())

# A section (category) must clear the same bar; these are the extra words a
# category name commonly uses ("Product intelligence", "Market strategy").
_SECTION_WORDS = set("""
intelligence strategy strategic operations operational commercial consumer customer customers shopper
ecommerce e-commerce digital shelf retail retailer retailers marketplace marketplaces after-sales
aftersales post-purchase pre-purchase quality-control supply chain merchandising marketing
""".split())

_MIN_SCORE = 2
_THEME_WEIGHT = 3

# Themes link a module to a category that never uses its exact words
# ("Instagram reach" -> Social & engagement, "Battery life" -> a product
# category). A category has a theme when its own name, description or
# modules use one of the theme's words.
_THEMES = {
    "social": """social engagement reach impressions likes shares followers influencer influencers views viral
                 post posts instagram twitter youtube facebook tiktok channel channels voice hashtag""",
    "product": """product feature features battery camera display screen sound audio performance quality defect
                  durability design size fit comfort software heat build material taste smell noise
                  connectivity spec specs gap gaps need needs""",
    "service": """warranty service support repair spare spares installation technician after-sales aftersales
                  claim claims return returns refund refunds replacement exchange""",
    "delivery": """delivery deliveries shipping logistics courier packaging package unboxing late delay delays
                   journey""",
    "price": """price prices pricing discount discounts offer offers deal deals cost costs mrp cheap expensive
                margin margins value coupon sale sales promotion promotions campaign""",
    "availability": """stock stocks availability available inventory listing listings assortment seller sellers
                       buy box out-of-stock""",
    "competition": """brand brands competitor competitors competitive comparison versus market share benchmark
                      white-space""",
    "audience": """audience demographic demographics region regions country countries geography geographic
                   location""",
    "trend": """trend trends emerging outlook forecast seasonality growth quarter""",
}
_THEME_STEMS = {name: {w[:5] if len(w) > 5 else w for w in words.split()} for name, words in _THEMES.items()}


def _themes(stems: set[str]) -> set[str]:
    return {name for name, theme in _THEME_STEMS.items() if stems & theme}


def _stem(word: str) -> str:
    """Crude stem so plurals / -ing forms match ("deliveries" ~ "delivery")."""
    word = word.strip("'-*").lower()
    return word[:5] if len(word) > 5 else word


def tokens(text: str) -> list[str]:
    return re.findall(r"[a-z][a-z0-9'-]+", (text or "").lower())


def _vocabulary() -> set[str]:
    words: set[str] = set(_CORE_TOPICS) | set(_PRICING_METRIC_WORDS)
    for key, synonyms in _SYNONYMS.items():
        words.add(key)
        for phrase in synonyms:
            words.update(tokens(phrase))
    for group in _GROUP_WORDS.values():
        words.update(group)
    return {_stem(w) for w in words if w not in _GENERIC}


_VOCAB = _vocabulary()
_SECTION_VOCAB = _VOCAB | {_stem(w) for w in _SECTION_WORDS}


def topic_words(text: str, extra_vocab: Iterable[str] = (), *, section: bool = False) -> list[str]:
    """The words of ``text`` that name an analysable subject."""
    vocab = (_SECTION_VOCAB if section else _VOCAB) | {_stem(w) for w in extra_vocab}
    return [w for w in tokens(text) if w not in _GENERIC and _stem(w) in vocab]


async def _llm_says_analysis(text: str, kind: str, domain: str) -> bool | None:
    """The configured LLM's yes/no, or None when there is no LLM / it failed."""
    from app.reporting.llm.factory import get_provider_chain  # noqa: PLC0415

    chain = [p for p in get_provider_chain(None) if p.name != "fallback"]
    if not chain:
        return None
    data = "product listings (prices, sellers, availability)" if domain == "pricing" else (
        "customer reviews and social media posts about products")
    schema = {
        "type": "object",
        "properties": {"is_analysis": {"type": "boolean"}, "reason": {"type": "string"}},
        "required": ["is_analysis"],
    }
    prompt = (
        f"A user wants to add a {kind} to a market-research report built from {data}.\n"
        f"They typed: {text!r}\n"
        f"Is this a meaningful data-analysis / report {kind} (a subject such data can be analysed for, "
        "e.g. 'battery life', 'delivery delays', 'price gaps by seller', 'customer experience')? "
        "Answer false for personal names, greetings, random or unrelated text.\n"
        'Return JSON: {"is_analysis": true|false, "reason": "..."}'
    )
    for provider in chain:
        try:
            raw = await provider.generate_structured(prompt, schema)
        except Exception:  # noqa: BLE001 - try the next provider
            continue
        if isinstance(raw.get("is_analysis"), bool):
            return raw["is_analysis"]
    return None


async def is_analysis_topic(
    text: str, domain: str, *, kind: str = "module", extra_vocab: Iterable[str] = (),
) -> bool:
    """True when ``text`` (name + goal / description) is something a report can
    analyse. ``extra_vocab``: words from the live catalog, so topics an
    operator already uses count too."""
    if topic_words(text, extra_vocab, section=(kind == "section")):
        return True
    verdict = await _llm_says_analysis(text, kind, domain)
    _log.info("event=analysis_topic_llm_check kind=%s verdict=%s", kind, verdict)
    return bool(verdict)


def module_words(name: str, goal: str, keywords: Iterable[str] = ()) -> set[str]:
    """Stems describing a new module: its name, goal and search keywords."""
    words = tokens(f"{name} {goal}") + [w for k in keywords for w in tokens(k)]
    return {_stem(w) for w in words if w not in _STOPWORDS and w not in _GENERIC}


def _weighted(text: str) -> set[str]:
    return {_stem(w) for w in tokens(text) if w not in _STOPWORDS and w not in _GENERIC}


def score_category(words: set[str], category: dict, sections: Iterable[dict]) -> int:
    """How well a category fits: shared words with its name (x3), its modules'
    names (x2) and the descriptions of both (x1), plus each shared theme."""
    sections = list(sections)
    name = _weighted(category.get("name") or "")
    sec_names = set().union(*(_weighted(s.get("name") or "") for s in sections)) if sections else set()
    descs = _weighted(category.get("description") or "")
    for s in sections:
        descs |= _weighted(s.get("description") or "")
    # Themes come from names only: long descriptions mention almost every
    # theme in passing and would make every category look related.
    module_themes = _themes(words)
    return (3 * len(words & name) + 2 * len(words & sec_names) + len(words & descs)
            + _THEME_WEIGHT * 2 * len(module_themes & _themes(name))
            + _THEME_WEIGHT * len(module_themes & _themes(sec_names)))


def best_category(
    words: set[str], categories: list[dict], sections_by_category: dict[str, list[dict]],
) -> dict | None:
    """The best-fitting category, or None when none scores at least
    ``_MIN_SCORE``. Ties go to the category listed first (lower display
    order); ``categories`` is expected in display order."""
    best, best_score = None, 0
    for cat in categories:
        score = score_category(words, cat, sections_by_category.get(cat["_id"], []))
        if score > best_score:
            best, best_score = cat, score
    return best if best_score >= _MIN_SCORE else None


def confidence_label(score: int) -> str:
    """Rough confidence band for a ``score_category`` result, surfaced to the
    AI-assisted module/section creation UI -- a hint for the user to judge,
    never applied automatically."""
    if score >= _MIN_SCORE * 3:
        return "high"
    if score >= _MIN_SCORE:
        return "medium"
    return "low"


def related_modules(words: set[str], candidates: Iterable[dict], *, limit: int = 3) -> list[dict]:
    """Existing sections (UI: modules) most related to ``words`` by name /
    description overlap, most related first -- surfaced so a near-duplicate
    module can be reused instead of recreated (today's only duplicate check
    is an exact, case-insensitive name match)."""
    scored = []
    for doc in candidates:
        other = _weighted(doc.get("name") or "") | _weighted(doc.get("description") or "")
        score = len(words & other)
        if score > 0:
            scored.append((score, doc))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [{"section_id": doc["_id"], "name": doc.get("name"), "score": score}
            for score, doc in scored[:limit]]


def catalog_vocabulary(categories: Iterable[dict], sections: Iterable[dict]) -> set[str]:
    """Topic words already used by the catalog (names only, minus generic ones)."""
    words: set[str] = set()
    for doc in [*categories, *sections]:
        words.update(w for w in tokens(doc.get("name") or "")
                     if w not in _STOPWORDS and w not in _GENERIC)
    return words
