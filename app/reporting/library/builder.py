"""Custom analytics modules built from what a user types ("+ Add module").

``build_definition`` turns a module name + analysis goal into a module
definition:

* if the goal is one of the built-in library analyses (packaging, delivery,
  churn, buy box, ...), that module is used;
* otherwise a custom definition is generated: the keywords that identify the
  topic in the data (the user's words, expanded with the review topic
  taxonomy and a synonym list, or by the configured LLM), the dimension to
  break it down by (brand / platform / product / month / country / seller /
  category), the metrics to calculate, the data fields it needs and the
  analysis instructions for the narrative.

``build_custom_module`` turns a stored definition into a ``LibraryModule``
whose calculation runs those metrics on the report's dataset, so a custom
module is computed, validated and rendered exactly like a library module.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from app.reporting.library.base import (
    DOMAIN_PRICING,
    DOMAIN_REVIEW,
    LIBRARY_VERSION,
    FieldRequirement,
    InsufficientData,
    LibraryModule,
    MetricDef,
    ReportTemplate,
    avg,
    compile_terms,
    evidence,
    group,
    pct,
    point,
    sentiment_stats,
    text_of,
)

CUSTOM_REVIEW_HANDLER = "custom_review_analysis"
CUSTOM_PRICING_HANDLER = "custom_pricing_analysis"
CUSTOM_HANDLERS = {DOMAIN_REVIEW: CUSTOM_REVIEW_HANDLER, DOMAIN_PRICING: CUSTOM_PRICING_HANDLER}

# Catalog group (report_modules) custom modules are stored in, per domain.
MIN_MATCHES = 3

# ── goal interpretation ─────────────────────────────────────────────────────

_STOPWORDS = set("""
a an the and or of for to in on at by with from about into over under per vs versus than as is are be
this that these those it its their our my your we they he she i me us them what which who how why when where
analysis analyse analyze analyzing analysing analytics module modules report reports section sections
insight insights data metric metrics measure measuring track tracking understand understanding check
customer customers user users people buyer buyers shopper shoppers review reviews reviewer reviewers
feedback opinion opinions comment comments mention mentions mentioned talk talking say saying said
show shows want need needs see find get give level levels overall total all any each every
issue issues problem problems complaint complaints experience experiences perception sentiment
good bad positive negative score scores rate rating ratings feel feels felt like think thinks
""".split())

# Words that qualify a topic ("sound quality", "battery life"): used only in
# the phrase when the goal has a more specific word.
_MODIFIERS = {"quality", "life", "level", "levels", "time", "overall", "general", "issue", "related"}

# In pricing goals these are the metrics, not the topic.
_PRICING_METRIC_WORDS = set("""
price prices pricing priced cost costs discount discounts discounted offer offers deal deals stock stocks
availability available listing listings level levels cheap cheaper expensive premium budget mrp
""".split())

_GROUP_WORDS = {
    "brand": ("brand", "brands", "competitor", "competitors", "competitive", "compare", "comparison", "versus"),
    "platform": ("platform", "platforms", "channel", "channels", "retailer", "retailers", "marketplace",
                 "marketplaces", "site", "sites", "store", "stores"),
    "month": ("month", "monthly", "trend", "trends", "time", "timeline", "quarter", "quarterly", "week", "weekly"),
    "country": ("country", "countries", "region", "regions", "regional", "geography", "geographic", "location"),
    "product": ("product", "products", "model", "models", "sku", "skus", "variant", "variants"),
    "seller": ("seller", "sellers", "vendor", "vendors", "merchant", "merchants"),
    "category": ("category", "categories", "segment", "segments"),
}
_GROUPS_FOR = {
    DOMAIN_REVIEW: ("brand", "platform", "product", "month", "country"),
    DOMAIN_PRICING: ("brand", "platform", "seller", "category"),
}
_GROUP_LABEL = {"brand": "Brand", "platform": "Platform", "product": "Product", "month": "Month",
                "country": "Country", "seller": "Seller", "category": "Category"}

_SYNONYMS = {
    "battery": ("battery", "charge", "charging", "charger", "backup", "drain*", "battery life"),
    "heat": ("heat*", "overheat*", "hot", "temperature", "warm"),
    "sound": ("sound", "audio", "speaker*", "volume", "bass", "loud*"),
    "display": ("display", "screen", "brightness", "resolution", "panel"),
    "screen": ("display", "screen", "brightness", "resolution", "panel"),
    "camera": ("camera", "photo*", "picture*", "lens", "video quality", "selfie"),
    "warranty": ("warranty", "guarantee", "warranty claim", "claim*"),
    "service": ("service", "customer care", "support", "service center", "service centre", "technician"),
    "support": ("support", "customer care", "customer service", "helpline", "service"),
    "installation": ("install*", "setup", "set up", "technician", "demo"),
    "price": ("price*", "pricing", "cost*", "expensive", "cheap", "overpriced", "value for money", "worth"),
    "value": ("value for money", "worth", "price*", "expensive", "cheap"),
    "durability": ("durab*", "sturdy", "broke", "broken", "lasting", "wear"),
    "quality": ("quality", "build quality", "defect*", "faulty", "durab*", "sturdy"),
    "size": ("size", "sizing", "fit", "fits", "tight", "loose", "small", "large"),
    "comfort": ("comfort*", "uncomfortable", "soft", "cushion*", "fit"),
    "noise": ("noise", "noisy", "loud", "silent", "quiet"),
    "smell": ("smell*", "odour", "odor", "fragrance"),
    "software": ("software", "update*", "app", "bug*", "firmware", "ui"),
    "connectivity": ("wifi", "wi-fi", "bluetooth", "network", "connect*", "signal"),
    "performance": ("performance", "speed", "fast", "slow", "lag*", "smooth", "hang*"),
    "design": ("design", "look*", "colour", "color", "style", "sleek", "premium"),
    "return": ("return*", "refund*", "replace*", "exchange"),
    "refund": ("refund*", "return*", "money back"),
    "fake": ("fake", "counterfeit", "duplicate", "original", "genuine"),
    "authenticity": ("fake", "counterfeit", "duplicate", "original", "genuine", "authentic*"),
}

# Built-in library modules a goal can name directly (domain, phrases).
_LIBRARY_TRIGGERS = {
    "audience_demographics": (DOMAIN_REVIEW, ("demographic", "audience", "verified buyer", "reviewer profile")),
    "geographic_distribution": (DOMAIN_REVIEW, ("geograph", "by country", "countries", "regional", "region wise")),
    "customer_journey_analysis": (DOMAIN_REVIEW, ("customer journey", "journey", "touchpoint", "funnel")),
    "retention_and_churn": (DOMAIN_REVIEW, ("retention", "churn", "loyalty", "repurchase", "repeat purchase")),
    "feature_gap_analysis": (DOMAIN_REVIEW, ("feature gap", "missing feature", "feature request", "unmet need",
                                             "wishlist")),
    "packaging_and_unboxing": (DOMAIN_REVIEW, ("packag", "unbox")),
    "emerging_trends": (DOMAIN_REVIEW, ("emerging", "trending topic", "rising topic", "new trend")),
    "market_share_estimation": (DOMAIN_REVIEW, ("market share",)),
    "delivery_speed_analysis": (DOMAIN_REVIEW, ("delivery", "shipping", "logistic")),
    "share_of_search": (DOMAIN_PRICING, ("share of search", "search share", "digital shelf", "visibility")),
    "buy_box_analysis": (DOMAIN_PRICING, ("buy box", "buybox")),
    "content_compliance": (DOMAIN_PRICING, ("content compliance", "listing quality", "listing content", "pdp")),
    "assortment_analysis": (DOMAIN_PRICING, ("assortment", "product range", "portfolio")),
    "margin_and_profitability": (DOMAIN_PRICING, ("margin", "profitab")),
}


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z][a-z0-9'-]+", (text or "").lower())


def match_library(name: str, goal: str, domain: str) -> str | None:
    """The built-in library module the goal names, if any."""
    hay = f" {name} {goal} ".lower()
    for module_id, (mod_domain, phrases) in _LIBRARY_TRIGGERS.items():
        if mod_domain == domain and any(p in hay for p in phrases):
            return module_id
    return None


def _group_by(text: str, domain: str) -> str:
    words = set(_tokens(text))
    for g in _GROUPS_FOR[domain]:
        if words & set(_GROUP_WORDS[g]):
            return g
    return "brand"


def _keywords(text: str, domain: str = DOMAIN_REVIEW) -> list[str]:
    """Topic keywords: the user's own words (prefix-matched when long), plus
    taxonomy theme keywords and synonyms they point at."""
    from app.reporting.nlp.topic_taxonomy import TAXONOMY  # noqa: PLC0415

    group_words = {w for ws in _GROUP_WORDS.values() for w in ws}
    words = [w for w in _tokens(text) if w not in _STOPWORDS and w not in group_words and len(w) >= 3
             and not (domain == DOMAIN_PRICING and w in _PRICING_METRIC_WORDS)]
    phrase_words = list(words)
    if any(w not in _MODIFIERS for w in words):
        words = [w for w in words if w not in _MODIFIERS]
    out: list[str] = []

    def add(k: str) -> None:
        if k not in out:
            out.append(k)

    for w in words:
        stem = re.sub(r"(ies|es|s|ing|ed)$", "", w) if len(w) > 5 else w
        add(f"{stem}*" if len(stem) >= 4 else w)
        for key, syns in _SYNONYMS.items():
            if stem.startswith(key) or (len(stem) >= 4 and key.startswith(stem)):
                for s in syns:
                    add(s)
        for themes in TAXONOMY.values():
            for theme, kws in themes.items():
                if w in kws or (len(stem) >= 4 and (stem in theme.lower()
                                                     or any(k.startswith(stem) for k in kws))):
                    for k in kws:
                        add(k)
    # A two-word goal ("battery life") also as a phrase.
    if 1 < len(phrase_words) <= 3:
        add(" ".join(phrase_words))
    return out[:30]


def _instructions(name: str, goal: str, group_label: str, domain: str) -> str:
    what = goal.strip() or name
    if domain == DOMAIN_PRICING:
        return (f"Analyse the product listings related to '{name}' ({what}). Compare {group_label.lower()}s on "
                "listing count, price level and range, discount depth and stock availability, and explain "
                "what the differences mean commercially. Use only the figures provided.")
    return (f"Analyse what customers say about '{name}' ({what}). Report how often it comes up, whether the "
            f"sentiment is better or worse than the overall review base, which {group_label.lower()}s are "
            "strongest and weakest on it, and what should be done. Quote the example mentions where useful "
            "and use only the figures provided.")


async def _llm_refine(name: str, goal: str, domain: str, definition: dict) -> dict:
    """Ask the configured LLM (if any) for better keywords / dimension /
    instructions; every field is validated and the rule-based value kept on
    anything invalid."""
    from app.reporting.llm.factory import get_provider_chain  # noqa: PLC0415

    chain = [p for p in get_provider_chain(None) if p.name != "fallback"]
    if not chain:
        return definition
    schema = {
        "type": "object",
        "properties": {
            "keywords": {"type": "array", "items": {"type": "string"}},
            "group_by": {"type": "string", "enum": list(_GROUPS_FOR[domain])},
            "analysis_instructions": {"type": "string"},
        },
        "required": ["keywords", "group_by", "analysis_instructions"],
    }
    source = "product listing titles and categories" if domain == DOMAIN_PRICING else "customer review text"
    prompt = (
        "You configure an analytics module for a market-research report.\n"
        f"Module name: {name}\nAnalysis goal: {goal or name}\n"
        f"The module selects records whose {source} mention the topic, then computes fixed metrics.\n"
        "Return JSON with: keywords (10-25 lowercase words or short phrases that identify the topic in "
        "that text; a trailing * means prefix match), group_by (the dimension to compare), and "
        "analysis_instructions (3-4 sentences telling an analyst what to conclude from the metrics).\n"
        f"Rule-based starting point: {json.dumps({k: definition[k] for k in ('keywords', 'group_by')})}\n"
        f"Schema: {json.dumps(schema)}"
    )
    for provider in chain:
        try:
            raw = await provider.generate_structured(prompt, schema)
        except Exception:  # noqa: BLE001 - any provider failure keeps the rule-based definition
            continue
        kws = [k.strip().lower() for k in raw.get("keywords") or []
               if isinstance(k, str) and 2 <= len(k.strip()) <= 40]
        if kws:
            definition["keywords"] = list(dict.fromkeys(kws))[:30]
        if raw.get("group_by") in _GROUPS_FOR[domain]:
            definition["group_by"] = raw["group_by"]
            definition["group_label"] = _GROUP_LABEL[raw["group_by"]]
        if isinstance(raw.get("analysis_instructions"), str) and len(raw["analysis_instructions"]) > 20:
            definition["analysis_instructions"] = raw["analysis_instructions"][:1200]
        definition["source"] = f"llm:{provider.name}"
        break
    return definition


async def suggest_module_ideas(
    existing_names: list[str], sample_texts: list[str], domain: str, limit: int = 5,
) -> list[dict]:
    """Ask the configured LLM for new "+ Add module" ideas grounded in a real
    sample of the scraped data, each on a theme not already covered by an
    existing module/section name -- a typing shortcut: pick one, its name and
    goal fill the form, and it still goes through the normal
    build/preview/create validation from there. Returns [] (never raises)
    when no LLM is configured, there is no sample to ground it in, or every
    provider fails -- this is a convenience, not something a report depends
    on."""
    from app.reporting.llm.factory import get_provider_chain  # noqa: PLC0415

    chain = [p for p in get_provider_chain(None) if p.name != "fallback"]
    if not chain or not sample_texts:
        return []
    schema = {
        "type": "object",
        "properties": {
            "suggestions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "goal": {"type": "string"}},
                    "required": ["name", "goal"],
                },
            },
        },
        "required": ["suggestions"],
    }
    source = "product listing titles" if domain == DOMAIN_PRICING else "customer review text"
    prompt = (
        "You suggest new analytics modules for a market-research report, each a distinct topic a "
        "section can be built from.\n"
        f"Already covered (do not suggest anything overlapping these): {', '.join(existing_names) or 'none yet'}\n"
        f"A real sample of the actual scraped {source} this report is built from:\n"
        + "\n".join(f"- {t[:200]}" for t in sample_texts) + "\n"
        f"Suggest up to {limit} new, specific module ideas grounded in what this sample actually "
        "discusses -- not generic retail boilerplate -- each on a genuinely different theme from the "
        "list above and from each other. For each, give a short 'name' (2-5 words) and a one-sentence "
        "'goal' describing what it analyses; name a comparison dimension only if it adds something "
        "(brand, platform, product, month, country / seller, category).\n"
        f"Schema: {json.dumps(schema)}"
    )
    for provider in chain:
        try:
            raw = await provider.generate_structured(prompt, schema)
        except Exception:  # noqa: BLE001 - try the next provider
            continue
        out = []
        for item in raw.get("suggestions") or []:
            name = (item.get("name") or "").strip()
            goal = (item.get("goal") or "").strip()
            if 3 <= len(name) <= 80 and goal:
                out.append({"name": name, "goal": goal[:400]})
        if out:
            return out[:limit]
    return []


async def refine_module_idea(
    name: str, goal: str, existing_names: list[str], sample_texts: list[str], domain: str, limit: int = 4,
) -> list[dict]:
    """Ask the configured LLM to improvise on a module the user is *already
    typing* (name + goal): sharper, more specific phrasings of the same idea,
    checked against a real sample of the scraped data and the catalog's
    existing names so a variant doesn't just restate something already
    covered. Unlike ``suggest_module_ideas`` (fresh, unrelated ideas), every
    variant here must stay the same topic as ``name``/``goal`` -- a rename
    and sharpening, not a new subject. Returns [] (never raises) when there
    is nothing typed yet, no LLM configured, or no sample to ground it in."""
    from app.reporting.llm.factory import get_provider_chain  # noqa: PLC0415

    chain = [p for p in get_provider_chain(None) if p.name != "fallback"]
    if not chain or not sample_texts or not name.strip():
        return []
    schema = {
        "type": "object",
        "properties": {
            "variants": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "goal": {"type": "string"}},
                    "required": ["name", "goal"],
                },
            },
        },
        "required": ["variants"],
    }
    source = "product listing titles" if domain == DOMAIN_PRICING else "customer review text"
    prompt = (
        "A user is drafting a new analytics module for a market-research report. They typed:\n"
        f"Name: {name!r}\nGoal: {goal!r}\n"
        f"A real sample of the actual scraped {source} this report is built from:\n"
        + "\n".join(f"- {t[:200]}" for t in sample_texts) + "\n"
        f"Already covered by other modules/sections (do not just restate one of these): "
        f"{', '.join(existing_names) or 'none yet'}\n"
        f"Verify this idea against the sample, then suggest up to {limit} improvised variants of "
        "THE SAME module -- sharper or more specific names and goals that better match the language and "
        "themes the sample actually uses, or narrow an overly broad goal into a clearer scope. Every "
        "variant must stay about the same subject the user typed, not a different theme. For each, give "
        "a short 'name' (2-5 words) and a one-sentence 'goal'; name a comparison dimension only if it "
        "adds something (brand, platform, product, month, country / seller, category).\n"
        f"Schema: {json.dumps(schema)}"
    )
    for provider in chain:
        try:
            raw = await provider.generate_structured(prompt, schema)
        except Exception:  # noqa: BLE001 - try the next provider
            continue
        out = []
        for item in raw.get("variants") or []:
            v_name = (item.get("name") or "").strip()
            v_goal = (item.get("goal") or "").strip()
            if 3 <= len(v_name) <= 80 and v_goal:
                out.append({"name": v_name, "goal": v_goal[:400]})
        if out:
            return out[:limit]
    return []


async def build_definition(name: str, goal: str, domain: str) -> dict:
    """A custom module definition for the typed name + goal (not yet saved)."""
    text = f"{name} {goal}"
    gb = _group_by(text, domain)
    definition = {
        "name": name.strip(),
        "goal": goal.strip(),
        "domain": domain,
        "keywords": _keywords(text, domain),
        "group_by": gb,
        "group_label": _GROUP_LABEL[gb],
        "analysis_instructions": _instructions(name, goal, _GROUP_LABEL[gb], domain),
        "source": "rules",
    }
    definition = await _llm_refine(name, goal, domain, definition)
    if not definition["keywords"]:
        raise ValueError("the module name/goal has no topic words to look for in the data; "
                         "describe the subject, e.g. 'battery life' or 'warranty claims'")
    module = build_custom_module("preview", definition)
    tpl = module.template
    definition.update({
        "metrics_to_calculate": [{"metric_id": m.metric_id, "label": m.label, "description": m.description,
                                  "unit": m.unit} for m in module.metrics],
        "data_fields_needed": [{"field": f.field, "label": f.label, "source": f.source,
                                "min_coverage_pct": f.min_coverage_pct} for f in module.fields],
        "report_schema": {
            "kpis": list(tpl.kpis),
            "table": {"title": tpl.table_title, "columns": [lbl for _, lbl in tpl.table_columns]},
            "chart": {"title": tpl.chart_title, "value": tpl.chart_value_key},
        },
    })
    return definition


def validate_definition(definition: dict) -> dict:
    """Server-side check of a stored definition before it is executed."""
    domain = definition.get("domain")
    if domain not in _GROUPS_FOR:
        raise ValueError(f"unknown domain '{domain}'")
    kws = definition.get("keywords")
    if not isinstance(kws, list) or not kws or not all(isinstance(k, str) and k.strip() for k in kws):
        raise ValueError("keywords must be a non-empty list of strings")
    if definition.get("group_by") not in _GROUPS_FOR[domain]:
        raise ValueError(f"group_by must be one of {_GROUPS_FOR[domain]}")
    return definition


# ── execution ───────────────────────────────────────────────────────────────

_GROUP_FIELD = {
    "brand": ("brand", "Brand", {"review": "products.brand", "pricing": "products.brand"}),
    "platform": ("platform", "Platform", {"review": "reviews.platform", "pricing": "products.platform"}),
    "product": ("product_name", "Product name", {"review": "reviews.product_name"}),
    "month": ("date", "Review date", {"review": "reviews.review_date"}),
    "country": ("country_code", "Country code", {"review": "reviews.country_code"}),
    "seller": ("seller", "Seller", {"pricing": "retailers.seller.seller_name"}),
    "category": ("category", "Category", {"pricing": "products.category"}),
}


def _group_value(record: dict, group_by: str):
    if group_by == "month":
        d = record.get("date")
        return d.strftime("%Y-%m") if d else None
    if group_by == "country":
        return (record.get("country_code") or "").upper() or None
    return record.get(_GROUP_FIELD[group_by][0])


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _term_counts(rows: list[dict], keywords: list[str], fn) -> list[tuple[str, int]]:
    counts = []
    for k in keywords:
        pat = compile_terms([k])
        n = sum(1 for r in rows if pat.search(fn(r)))
        if n:
            counts.append((k.rstrip("*"), n))
    return sorted(counts, key=lambda kv: -kv[1])


def _review_compute(definition: dict):
    keywords = definition["keywords"]
    pattern = compile_terms(keywords)
    gb, label = definition["group_by"], definition["group_label"]
    topic = definition["name"]

    def compute(records: list[dict], ctx: dict) -> dict:
        matched = [r for r in records if pattern.search(text_of(r))]
        if len(matched) < MIN_MATCHES:
            raise InsufficientData(
                f"only {len(matched)} of {len(records)} reviews mention {topic} "
                f"(looked for: {', '.join(k.rstrip('*') for k in keywords[:8])}); {MIN_MATCHES} needed")
        overall, st = sentiment_stats(records), sentiment_stats(matched)
        totals = group(records, lambda r: _group_value(r, gb))
        rows = []
        for key, seg in group(matched, lambda r: _group_value(r, gb)).items():
            s = sentiment_stats(seg)
            rows.append({"group": key, "mentions": len(seg),
                         "mention_rate_pct": pct(len(seg), len(totals.get(key, seg))),
                         "net_sentiment": s["net_sentiment"], "negative_pct": s["negative_pct"],
                         "average_rating": s["average_rating"]})
        rows.sort(key=(lambda r: r["group"]) if gb == "month" else (lambda r: -r["mentions"]))
        rating_gap = (round(st["average_rating"] - overall["average_rating"], 2)
                      if st["average_rating"] is not None and overall["average_rating"] is not None else None)
        kpis = {"mentions": len(matched), "mention_rate_pct": pct(len(matched), len(records)),
                "net_sentiment": st["net_sentiment"], "negative_pct": st["negative_pct"],
                "average_rating": st["average_rating"], "rating_gap": rating_gap}
        terms = _term_counts(matched, keywords, text_of)[:6]
        diff = round(st["net_sentiment"] - overall["net_sentiment"], 1)
        insights = [
            point(f"How much {topic} comes up",
                  f"{len(matched)} of {len(records)} reviews ({kpis['mention_rate_pct']}%) mention {topic}"
                  + (f"; most often as {', '.join(f'“{t}” ({n})' for t, n in terms[:3])}." if terms else "."),
                  None, ["mentions", "mention_rate_pct"]),
            point(f"Sentiment on {topic}",
                  f"Net sentiment on these reviews is {st['net_sentiment']} vs {overall['net_sentiment']} across all "
                  f"reviews ({'+' if diff >= 0 else ''}{diff}); {st['negative_pct']}% are negative"
                  + (f" and the average rating is {st['average_rating']} ({'+' if rating_gap >= 0 else ''}{rating_gap} vs all)."
                     if rating_gap is not None else "."),
                  ("A strength to promote." if diff >= 10 else
                   "A pain point dragging overall satisfaction down." if diff <= -10 else
                   "In line with overall sentiment."),
                  ["net_sentiment", "negative_pct", "rating_gap"]),
        ]
        sized = [r for r in rows if r["mentions"] >= 5]
        if len(sized) > 1 and gb != "month":
            worst = min(sized, key=lambda r: r["net_sentiment"])
            best = max(sized, key=lambda r: r["net_sentiment"])
            insights.append(point(
                f"{label} comparison",
                f"On {topic}, {best['group']} scores best (net {best['net_sentiment']}) and {worst['group']} worst "
                f"(net {worst['net_sentiment']}, {worst['negative_pct']}% negative).",
                f"Look at what {best['group']} does differently.", ["net_sentiment"]))
        neg = [r for r in matched if r.get("sentiment") == "negative"]
        pos = [r for r in matched if r.get("sentiment") == "positive"]
        notes = [f"Reviews selected when their text mentions: {', '.join(k.rstrip('*') for k in keywords)}."]
        if terms:
            notes.append("Most frequent terms: " + ", ".join(f"{t} ({n})" for t, n in terms) + ".")
        return {"kpis": kpis, "rows": rows, "insights": insights,
                "evidence": evidence(neg, 2) + evidence(pos, 2), "notes": notes}

    return compute


def _pricing_compute(definition: dict):
    keywords = definition["keywords"]
    pattern = compile_terms(keywords)
    gb = definition["group_by"]
    topic = definition["name"]

    def hay(r):
        return " ".join(str(r.get(k) or "") for k in ("product_name", "category", "subcategory", "brand"))

    def compute(records: list[dict], ctx: dict) -> dict:
        matched = [r for r in records if pattern.search(hay(r))]
        if len(matched) < MIN_MATCHES:
            raise InsufficientData(
                f"only {len(matched)} of {len(records)} listings match {topic} "
                f"(looked for: {', '.join(k.rstrip('*') for k in keywords[:8])}); {MIN_MATCHES} needed")
        rows = []
        for key, seg in group(matched, lambda r: _group_value(r, gb)).items():
            prices = [p for p in (_num(r.get("final_effective_price")) for r in seg) if p]
            stocked = [r for r in seg if r.get("in_stock") is not None or r.get("availability_status")]
            in_stock = [r for r in stocked if r.get("in_stock") is True or
                        ("in" in str(r.get("availability_status") or "").lower()
                         and "out" not in str(r.get("availability_status") or "").lower())]
            rows.append({"group": key, "listings": len(seg), "share_pct": pct(len(seg), len(matched)),
                         "avg_price": avg(prices), "min_price": min(prices, default=None),
                         "max_price": max(prices, default=None),
                         "avg_discount_pct": avg((_num(r.get("discount_percentage")) for r in seg), 1),
                         "in_stock_pct": pct(len(in_stock), len(stocked)) if stocked else None})
        rows.sort(key=lambda r: -r["listings"])
        prices = [p for p in (_num(r.get("final_effective_price")) for r in matched) if p]
        kpis = {"listings": len(matched), "share_of_listings_pct": pct(len(matched), len(records)),
                "avg_price": avg(prices), "avg_discount_pct": avg((_num(r.get("discount_percentage")) for r in matched), 1),
                "groups": len(rows)}
        insights = [point(f"{topic} listings",
                          f"{len(matched)} of {len(records)} listings ({kpis['share_of_listings_pct']}%) match {topic}, "
                          f"across {len(rows)} {definition['group_label'].lower()}(s).",
                          None, ["listings", "share_of_listings_pct", "groups"])]
        if prices:
            insights.append(point("Price level",
                                  f"Average effective price is {kpis['avg_price']} (range {min(prices)} to {max(prices)}), "
                                  f"with an average discount of {kpis['avg_discount_pct']}%.",
                                  None, ["avg_price", "avg_discount_pct"]))
        return {"kpis": kpis, "rows": rows, "insights": insights,
                "notes": [f"Listings selected when title/category mentions: "
                          f"{', '.join(k.rstrip('*') for k in keywords)}."]}

    return compute


def definition_version(definition: dict) -> str:
    digest = hashlib.sha256(json.dumps(
        {k: definition.get(k) for k in ("keywords", "group_by", "domain")}, sort_keys=True).encode()).hexdigest()
    return f"{LIBRARY_VERSION}:{digest[:12]}"


def build_custom_module(module_id: str, definition: dict) -> LibraryModule:
    """A runnable module for a custom definition (see module docstring)."""
    domain = definition["domain"]
    gb, label = definition["group_by"], definition.get("group_label") or _GROUP_LABEL[definition["group_by"]]
    field, field_label, sources = _GROUP_FIELD[gb]
    group_req = FieldRequirement(field, field_label, sources.get(domain, ""), 30)
    if domain == DOMAIN_PRICING:
        fields = (FieldRequirement("product_name", "Product title", "products.title", 50), group_req)
        metrics = (
            MetricDef("listings", "Matching listings", "Listings whose title/category matches the topic."),
            MetricDef("share_of_listings_pct", "Share of listings", "Matching listings / all listings.", "%"),
            MetricDef("avg_price", "Avg price", "Average effective selling price of matching listings."),
            MetricDef("avg_discount_pct", "Avg discount", "Average listed discount of matching listings.", "%"),
            MetricDef("groups", f"{label}s", f"Distinct {label.lower()}s among matching listings."),
        )
        template = ReportTemplate(
            kpis=("listings", "share_of_listings_pct", "avg_price", "avg_discount_pct"),
            table_title=f"{definition['name']} by {label.lower()}",
            table_columns=(("group", label), ("listings", "Listings"), ("share_pct", "Share %"),
                           ("avg_price", "Avg price"), ("min_price", "Min"), ("max_price", "Max"),
                           ("avg_discount_pct", "Avg discount %"), ("in_stock_pct", "In stock %")),
            chart_label_key="group", chart_value_key="listings", chart_title=f"Matching listings by {label.lower()}")
        compute = _pricing_compute(definition)
    else:
        fields = (FieldRequirement("text", "Review text", "reviews.review_text", 50), group_req)
        metrics = (
            MetricDef("mentions", "Mentions", "Reviews whose text mentions the topic."),
            MetricDef("mention_rate_pct", "Mention rate", "Mentions / all reviews in scope.", "%"),
            MetricDef("net_sentiment", "Net sentiment", "Positive % minus negative % of the mentions."),
            MetricDef("negative_pct", "Negative share", "Share of mentions that are negative.", "%"),
            MetricDef("average_rating", "Avg rating", "Average star rating of the mentions."),
            MetricDef("rating_gap", "Rating vs all", "Avg rating of mentions minus avg rating of all reviews."),
        )
        template = ReportTemplate(
            kpis=("mentions", "mention_rate_pct", "net_sentiment", "negative_pct", "average_rating"),
            table_title=f"{definition['name']} by {label.lower()}",
            table_columns=(("group", label), ("mentions", "Mentions"),
                           ("mention_rate_pct", f"% of {label.lower()} reviews"),
                           ("net_sentiment", "Net sent."), ("negative_pct", "Neg %"),
                           ("average_rating", "Avg rating")),
            chart_label_key="group", chart_value_key="mention_rate_pct" if gb != "month" else "mentions",
            chart_title=("Mentions by month" if gb == "month" else f"Mention rate by {label.lower()}"),
            chart_unit="" if gb == "month" else "%")
        compute = _review_compute(definition)

    return LibraryModule(
        module_id=module_id, name=definition["name"], category="custom", domain=domain,
        summary=definition.get("goal") or definition["name"],
        description=definition.get("goal") or f"Custom analysis of {definition['name']}.",
        fields=fields, metrics=metrics, template=template,
        prompt=definition.get("analysis_instructions") or "",
        compute=compute, version=definition_version(definition),
    )


def preview_payload(result: dict, rows: int = 5) -> dict[str, Any]:
    """The part of a module result shown in the Add-module preview."""
    table = result.get("table") or {}
    return {
        "status": result.get("status"),
        "reason": result.get("reason"),
        "records_analysed": result.get("records_analysed"),
        "coverage": result.get("coverage"),
        "kpis": result.get("kpis") or [],
        "table": {"title": table.get("title"), "columns": table.get("columns") or [],
                  "rows": (table.get("rows") or [])[:rows]},
        "insights": [i.get("observation") for i in result.get("insights") or []][:3],
        "notes": result.get("notes") or [],
    }
