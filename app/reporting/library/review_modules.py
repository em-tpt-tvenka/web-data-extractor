"""Library modules computed from enriched reviews (review domain).

Each record is one review as produced by ``ReportDataService.fetch``:
``review_id, platform, product_id, product_name, brand, category, rating,
title, text, date, country_code, language, verified_purchase,
helpful_votes, sentiment, aspects, complaints``.
"""

from __future__ import annotations

import re
from datetime import timedelta

from app.reporting.library.base import (
    DOMAIN_REVIEW,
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

CAT_AUDIENCE = "lib_audience_geography"
CAT_EXPERIENCE = "lib_customer_experience"
CAT_PRODUCT_MARKET = "lib_product_market"

_F_TEXT = FieldRequirement("text", "Review text", "reviews.review_text", 50)
_F_BRAND = FieldRequirement("brand", "Brand", "products.brand", 30)
_F_PLATFORM = FieldRequirement("platform", "Platform", "reviews.platform", 50)
_F_DATE = FieldRequirement("date", "Review date", "reviews.review_date", 50)


def _mentions(records: list[dict], pattern: re.Pattern) -> list[dict]:
    return [r for r in records if pattern.search(text_of(r))]


# ── audience_demographics ───────────────────────────────────────────────────

def _audience(records: list[dict], ctx: dict) -> dict:
    n = len(records)
    verified = [r for r in records if r.get("verified_purchase") is True]
    unverified = [r for r in records if r.get("verified_purchase") is False]
    engaged = [r for r in records if (r.get("helpful_votes") or 0) > 0]
    langs = group(records, lambda r: (r.get("language") or "").lower() or None)
    top_lang, top_lang_rows = max(langs.items(), key=lambda kv: len(kv[1])) if langs else (None, [])

    rows: list[dict] = []
    for label, seg in (("Verified buyers", verified), ("Unverified reviewers", unverified),
                       ("Reviewers with helpful votes", engaged)):
        if seg:
            st = sentiment_stats(seg)
            rows.append({"dimension": "Purchase / engagement", "segment": label, "reviews": len(seg),
                         "share_pct": pct(len(seg), n), **st})
    for lang, seg in sorted(langs.items(), key=lambda kv: -len(kv[1]))[:8]:
        st = sentiment_stats(seg)
        rows.append({"dimension": "Language", "segment": lang, "reviews": len(seg),
                     "share_pct": pct(len(seg), n), **st})

    v_stats, u_stats = sentiment_stats(verified), sentiment_stats(unverified)
    kpis = {
        "verified_share_pct": pct(len(verified), n),
        "engaged_share_pct": pct(len(engaged), n),
        "languages": len(langs),
        "top_language_share_pct": pct(len(top_lang_rows), n),
        "verified_net_sentiment": v_stats["net_sentiment"] if verified else None,
    }
    insights = [point(
        "Verified-buyer base",
        f"{kpis['verified_share_pct']}% of the {n} reviews come from verified buyers"
        + (f" (net sentiment {v_stats['net_sentiment']} vs {u_stats['net_sentiment']} for unverified)."
           if verified and unverified else "."),
        "Weight conclusions toward verified-buyer feedback, which reflects actual ownership.",
        ["verified_share_pct", "verified_net_sentiment"])]
    if top_lang:
        insights.append(point(
            "Language reach",
            f"Reviews are written in {kpis['languages']} language(s); '{top_lang}' accounts for "
            f"{kpis['top_language_share_pct']}%.",
            "Localise listing content and support for the dominant review languages.",
            ["languages", "top_language_share_pct"]))
    insights.append(point(
        "Engaged reviewers",
        f"{kpis['engaged_share_pct']}% of reviews received helpful votes from other shoppers.",
        "Helpful-voted reviews shape purchase decisions; monitor and respond to them first.",
        ["engaged_share_pct"]))
    return {"kpis": kpis, "rows": rows, "insights": insights,
            "evidence": evidence(sorted(engaged, key=lambda r: -(r.get("helpful_votes") or 0)))}


AUDIENCE = LibraryModule(
    module_id="audience_demographics",
    name="Audience Profile & Demographics",
    category=CAT_AUDIENCE, domain=DOMAIN_REVIEW,
    summary="Who is reviewing: verified-buyer share, review languages and engaged reviewers, "
            "with sentiment per segment.",
    description="Profiles the reviewing audience by purchase verification, language and engagement, "
                "and how sentiment differs between those segments.",
    fields=(FieldRequirement("verified_purchase", "Verified purchase flag", "reviews.verified_purchase", 30),
            FieldRequirement("language", "Review language", "reviews.language", 30)),
    metrics=(
        MetricDef("verified_share_pct", "Verified buyers", "Share of reviews from verified purchases.", "%"),
        MetricDef("engaged_share_pct", "Helpful-voted", "Share of reviews with at least one helpful vote.", "%"),
        MetricDef("languages", "Languages", "Distinct review languages."),
        MetricDef("top_language_share_pct", "Top language share", "Share of reviews in the most common language.", "%"),
        MetricDef("verified_net_sentiment", "Verified net sentiment",
                  "Positive % minus negative % among verified-buyer reviews."),
    ),
    template=ReportTemplate(
        kpis=("verified_share_pct", "engaged_share_pct", "languages", "top_language_share_pct"),
        table_title="Audience segments",
        table_columns=(("dimension", "Dimension"), ("segment", "Segment"), ("reviews", "Reviews"),
                       ("share_pct", "Share %"), ("net_sentiment", "Net sent."),
                       ("negative_pct", "Neg %"), ("average_rating", "Avg rating")),
        chart_label_key="segment", chart_value_key="share_pct",
        chart_title="Share of reviews by audience segment", chart_unit="%"),
    prompt="Analyse who is reviewing the products. Compare verified buyers with unverified reviewers "
           "and the language segments on volume and sentiment, flag segments whose sentiment differs "
           "materially from the overall audience, and say what that means for targeting and support. "
           "Do not infer age, gender or income: the data has none.",
    compute=_audience,
    method_note="Scraped reviews carry no age, gender or income data; the audience is profiled by "
                "purchase verification, review language and engagement.",
)


# ── geographic_distribution ─────────────────────────────────────────────────

def _geography(records: list[dict], ctx: dict) -> dict:
    n = len(records)
    by_country = group(records, lambda r: (r.get("country_code") or "").upper() or None)
    rows = []
    for country, seg in sorted(by_country.items(), key=lambda kv: -len(kv[1])):
        st = sentiment_stats(seg)
        rows.append({"country": country, "reviews": len(seg), "share_pct": pct(len(seg), n),
                     "brands": len({r.get("brand") for r in seg if r.get("brand")}), **st})
    if not rows:
        raise InsufficientData("no review carries a country code")
    top = rows[0]
    sized = [r for r in rows if r["reviews"] >= 10] or rows
    best = max(sized, key=lambda r: r["net_sentiment"])
    worst = min(sized, key=lambda r: r["net_sentiment"])
    kpis = {"countries": len(rows), "top_country_share_pct": top["share_pct"],
            "best_country_net_sentiment": best["net_sentiment"],
            "worst_country_net_sentiment": worst["net_sentiment"]}
    insights = [point("Geographic concentration",
                      f"{len(rows)} countr{'y' if len(rows) == 1 else 'ies'} represented; {top['country']} "
                      f"accounts for {top['share_pct']}% of reviews.",
                      "Findings mostly describe the leading market; treat smaller markets as directional.",
                      ["countries", "top_country_share_pct"])]
    if len(sized) > 1 and best is not worst:
        insights.append(point(
            "Regional sentiment gap",
            f"Net sentiment is highest in {best['country']} ({best['net_sentiment']}) and lowest in "
            f"{worst['country']} ({worst['net_sentiment']}).",
            f"Investigate market-specific issues (delivery, pricing, service) in {worst['country']}.",
            ["best_country_net_sentiment", "worst_country_net_sentiment"]))
    neg = [r for r in records if (r.get("country_code") or "").upper() == worst["country"]
           and r.get("sentiment") == "negative"]
    return {"kpis": kpis, "rows": rows, "insights": insights, "evidence": evidence(neg)}


GEOGRAPHY = LibraryModule(
    module_id="geographic_distribution",
    name="Geographic Distribution",
    category=CAT_AUDIENCE, domain=DOMAIN_REVIEW,
    summary="Review volume, share and sentiment by country/market.",
    description="Shows where the customer conversation comes from and which markets are happier or "
                "less satisfied than others.",
    fields=(FieldRequirement("country_code", "Country code", "reviews.country_code", 30),),
    metrics=(
        MetricDef("countries", "Countries", "Distinct countries in the reviews."),
        MetricDef("top_country_share_pct", "Top country share", "Share of reviews from the largest market.", "%"),
        MetricDef("best_country_net_sentiment", "Best market net sent.",
                  "Highest net sentiment among markets with 10+ reviews."),
        MetricDef("worst_country_net_sentiment", "Weakest market net sent.",
                  "Lowest net sentiment among markets with 10+ reviews."),
    ),
    template=ReportTemplate(
        kpis=("countries", "top_country_share_pct", "best_country_net_sentiment", "worst_country_net_sentiment"),
        table_title="Reviews by country",
        table_columns=(("country", "Country"), ("reviews", "Reviews"), ("share_pct", "Share %"),
                       ("brands", "Brands"), ("net_sentiment", "Net sent."), ("negative_pct", "Neg %"),
                       ("average_rating", "Avg rating")),
        chart_label_key="country", chart_value_key="reviews", chart_title="Reviews by country"),
    prompt="Analyse how review volume and sentiment are distributed across countries. Identify the "
           "dominant markets, markets whose sentiment is materially weaker or stronger, and the likely "
           "operational causes only where the evidence supports them. Flag small-sample markets.",
    compute=_geography,
)


# ── customer_journey_analysis ───────────────────────────────────────────────

_JOURNEY_STAGES = (
    ("Discovery & research", ("research*", "compar*", "recommended", "suggested", "youtube", "advert*",
                              "read the reviews", "looking for", "searched")),
    ("Purchase & checkout", ("order*", "bought", "purchas*", "checkout", "payment", "emi", "coupon",
                             "bank offer", "cashback", "invoice")),
    ("Delivery & arrival", ("deliver*", "shipping", "shipped", "courier", "arriv*", "dispatch*", "parcel")),
    ("Setup & installation", ("install*", "setup", "set up", "demo", "configur*", "unbox*", "pairing")),
    ("Everyday use", ("daily use", "using it", "usage", "performance", "battery", "works well",
                      "after using", "months of use", "weeks of use")),
    ("Support & after-sales", ("customer care", "customer service", "service center", "service centre",
                               "warranty", "repair*", "replac*", "return*", "refund*", "technician")),
)
_JOURNEY_PATTERNS = [(name, compile_terms(terms)) for name, terms in _JOURNEY_STAGES]


def _journey(records: list[dict], ctx: dict) -> dict:
    n = len(records)
    rows, friction_ids = [], set()
    for stage, pat in _JOURNEY_PATTERNS:
        seg = _mentions(records, pat)
        if not seg:
            continue
        st = sentiment_stats(seg)
        friction_ids.update(r["review_id"] for r in seg if r.get("sentiment") == "negative")
        rows.append({"stage": stage, "mentions": len(seg), "share_pct": pct(len(seg), n), **st})
    if not rows:
        raise InsufficientData("no review mentions a customer-journey stage")
    weakest = min(rows, key=lambda r: r["net_sentiment"])
    strongest = max(rows, key=lambda r: r["net_sentiment"])
    kpis = {"stages_mentioned": len(rows), "friction_rate_pct": pct(len(friction_ids), n),
            "weakest_stage_net_sentiment": weakest["net_sentiment"],
            "strongest_stage_net_sentiment": strongest["net_sentiment"]}
    insights = [
        point("Weakest journey stage",
              f"'{weakest['stage']}' has the lowest net sentiment ({weakest['net_sentiment']}) across "
              f"{weakest['mentions']} mentions; {weakest['negative_pct']}% of them are negative.",
              f"Prioritise fixes in {weakest['stage'].lower()} -- it is where the experience breaks most.",
              ["weakest_stage_net_sentiment"]),
        point("Strongest journey stage",
              f"'{strongest['stage']}' is the best-rated stage (net sentiment {strongest['net_sentiment']}).",
              "Use this strength in messaging and protect it when changing processes.",
              ["strongest_stage_net_sentiment"]),
        point("Journey friction",
              f"{kpis['friction_rate_pct']}% of all reviews describe a negative experience at one or more stages.",
              None, ["friction_rate_pct"]),
    ]
    weak_pat = dict(_JOURNEY_PATTERNS)[weakest["stage"]]
    ev = [r for r in _mentions(records, weak_pat) if r.get("sentiment") == "negative"]
    rows.sort(key=lambda r: -r["mentions"])
    return {"kpis": kpis, "rows": rows, "insights": insights, "evidence": evidence(ev)}


JOURNEY = LibraryModule(
    module_id="customer_journey_analysis",
    name="Customer Journey Analysis",
    category=CAT_EXPERIENCE, domain=DOMAIN_REVIEW,
    summary="Maps reviews to journey stages (research, purchase, delivery, setup, use, support) "
            "with mention volume and sentiment per stage.",
    description="Shows at which step of the buying and ownership journey customers are delighted or "
                "frustrated, so fixes target the right stage.",
    fields=(_F_TEXT,),
    metrics=(
        MetricDef("stages_mentioned", "Stages mentioned", "Journey stages with at least one mention."),
        MetricDef("friction_rate_pct", "Journey friction", "Share of reviews negative about any stage.", "%"),
        MetricDef("weakest_stage_net_sentiment", "Weakest stage net sent.", "Lowest net sentiment of any stage."),
        MetricDef("strongest_stage_net_sentiment", "Strongest stage net sent.", "Highest net sentiment of any stage."),
    ),
    template=ReportTemplate(
        kpis=("stages_mentioned", "friction_rate_pct", "weakest_stage_net_sentiment",
              "strongest_stage_net_sentiment"),
        table_title="Sentiment by journey stage",
        table_columns=(("stage", "Stage"), ("mentions", "Mentions"), ("share_pct", "Share of reviews %"),
                       ("net_sentiment", "Net sent."), ("positive_pct", "Pos %"), ("negative_pct", "Neg %"),
                       ("average_rating", "Avg rating")),
        chart_label_key="stage", chart_value_key="net_sentiment", chart_title="Net sentiment by journey stage"),
    prompt="Analyse the customer journey stage by stage (discovery, purchase, delivery, setup, use, "
           "support). Identify where friction concentrates, which stage drives most negative sentiment "
           "and which is a strength, and recommend where to intervene first.",
    compute=_journey,
    method_note="Stages are detected from keywords in review text; one review can mention several stages.",
)


# ── retention_and_churn ─────────────────────────────────────────────────────

_LOYAL = compile_terms((
    "buy again", "buying again", "purchase again", "repurchas*", "bought another", "second one",
    "another one", "will recommend", "would recommend", "highly recommend", "recommend it",
    "recommend this", "loyal", "always buy", "always use", "upgraded from", "my second", "my third",
    "fan of", "never disappoint*"))
_CHURN = compile_terms((
    "return*", "refund*", "switch* to", "switched from", "never buy", "never again", "not buy again",
    "won't buy", "will not buy", "not recommend", "don't recommend", "do not recommend", "regret*",
    "waste of money", "going back to", "moving to", "last time", "disappoint*", "uninstall*"))


def _retention(records: list[dict], ctx: dict) -> dict:
    n = len(records)
    loyal = _mentions(records, _LOYAL)
    churn = [r for r in _mentions(records, _CHURN) if r.get("sentiment") in ("negative", "mixed")]
    loyal_ids, churn_ids = {r["review_id"] for r in loyal}, {r["review_id"] for r in churn}
    rows = []
    for brand, seg in sorted(group(records, lambda r: r.get("brand")).items(), key=lambda kv: -len(kv[1])):
        lc = sum(1 for r in seg if r["review_id"] in loyal_ids)
        cc = sum(1 for r in seg if r["review_id"] in churn_ids)
        rows.append({"brand": brand, "reviews": len(seg), "loyalty_pct": pct(lc, len(seg)),
                     "churn_risk_pct": pct(cc, len(seg)),
                     "net_retention_index": round(pct(lc, len(seg)) - pct(cc, len(seg)), 1),
                     "average_rating": avg(r.get("rating") for r in seg)})
    kpis = {"loyalty_rate_pct": pct(len(loyal), n), "churn_risk_rate_pct": pct(len(churn), n),
            "net_retention_index": round(pct(len(loyal), n) - pct(len(churn), n), 1),
            "brands_at_risk": sum(1 for r in rows if r["net_retention_index"] < 0)}
    insights = [point(
        "Loyalty vs churn signals",
        f"{kpis['loyalty_rate_pct']}% of reviews express repurchase/recommendation intent and "
        f"{kpis['churn_risk_rate_pct']}% express return, switching or no-repurchase intent "
        f"(net retention index {kpis['net_retention_index']}).",
        "A negative index means more customers signal leaving than staying.",
        ["loyalty_rate_pct", "churn_risk_rate_pct", "net_retention_index"])]
    sized = [r for r in rows if r["reviews"] >= 10]
    if sized:
        low = min(sized, key=lambda r: r["net_retention_index"])
        insights.append(point(
            "Highest churn exposure",
            f"{low['brand']} has the weakest net retention index ({low['net_retention_index']}): "
            f"{low['churn_risk_pct']}% churn-risk vs {low['loyalty_pct']}% loyalty mentions.",
            "Review the drivers in its churn-risk reviews before they show up as lost sales.",
            ["brands_at_risk"]))
    rows.sort(key=lambda r: r["net_retention_index"])
    return {"kpis": kpis, "rows": rows, "insights": insights, "evidence": evidence(churn)}


RETENTION = LibraryModule(
    module_id="retention_and_churn",
    name="Retention & Churn Signals",
    category=CAT_EXPERIENCE, domain=DOMAIN_REVIEW,
    summary="Repurchase/recommend intent vs return, switching and no-repurchase intent, per brand.",
    description="Estimates customer loyalty and churn risk from what reviewers say about buying again, "
                "recommending, returning or switching.",
    fields=(_F_TEXT, _F_BRAND),
    metrics=(
        MetricDef("loyalty_rate_pct", "Loyalty signals", "Share of reviews with repurchase/recommend intent.", "%"),
        MetricDef("churn_risk_rate_pct", "Churn-risk signals",
                  "Share of reviews (negative/mixed) with return, switching or no-repurchase intent.", "%"),
        MetricDef("net_retention_index", "Net retention index", "Loyalty % minus churn-risk %."),
        MetricDef("brands_at_risk", "Brands at risk", "Brands whose net retention index is below zero."),
    ),
    template=ReportTemplate(
        kpis=("loyalty_rate_pct", "churn_risk_rate_pct", "net_retention_index", "brands_at_risk"),
        table_title="Retention signals by brand",
        table_columns=(("brand", "Brand"), ("reviews", "Reviews"), ("loyalty_pct", "Loyalty %"),
                       ("churn_risk_pct", "Churn risk %"), ("net_retention_index", "Net index"),
                       ("average_rating", "Avg rating")),
        chart_label_key="brand", chart_value_key="net_retention_index",
        chart_title="Net retention index by brand"),
    prompt="Assess loyalty and churn risk from stated intent in reviews. Compare brands on loyalty vs "
           "churn-risk signals, name the brands most exposed, and summarise the reasons customers give "
           "for returning or switching, using only the evidence provided.",
    compute=_retention,
    method_note="Intent is detected from phrases in review text (e.g. 'buy again', 'returned', "
                "'switched to'); it is stated intent, not observed repeat purchases.",
)


# ── feature_gap_analysis ────────────────────────────────────────────────────

_GAP = re.compile(
    r"\b(wish (it|they|there|this) (had|has|was|were|came|could)|should (have|come with|include|add)|"
    r"lacks?|lacking|missing|no option (to|for)|(doesn'?t|does not|didn'?t|did not) (have|support|come with)|"
    r"not (available|supported|included)|needs? (a|an|more|better)|would be (nice|better|great|good) (if|to)|"
    r"hope (they|you) (add|improve)|absent|no (support|provision) for)\b", re.IGNORECASE)


def _feature_gap(records: list[dict], ctx: dict) -> dict:
    n = len(records)
    gaps = [r for r in records if _GAP.search(text_of(r))]
    if not gaps:
        raise InsufficientData("no review states a missing feature or improvement request")
    by_area: dict[str, list[dict]] = {}
    for r in gaps:
        areas = [a.get("theme") for a in (r.get("aspects") or []) if a.get("theme")] or ["General / unspecified"]
        for a in areas:
            by_area.setdefault(a, []).append(r)
    rows = []
    for area, seg in sorted(by_area.items(), key=lambda kv: -len(kv[1])):
        brands = sorted({r.get("brand") for r in seg if r.get("brand")})
        rows.append({"area": area, "requests": len(seg), "share_pct": pct(len(seg), len(gaps)),
                     "brands": ", ".join(brands[:4]) + (" …" if len(brands) > 4 else ""),
                     "negative_pct": sentiment_stats(seg)["negative_pct"],
                     "average_rating": avg(r.get("rating") for r in seg)})
    top = rows[0]
    kpis = {"gap_mention_rate_pct": pct(len(gaps), n), "gap_areas": len(rows),
            "top_gap_share_pct": top["share_pct"],
            "gap_avg_rating": avg(r.get("rating") for r in gaps)}
    insights = [
        point("Unmet needs",
              f"{kpis['gap_mention_rate_pct']}% of reviews ({len(gaps)}) name a missing feature or a "
              f"wished-for improvement, across {kpis['gap_areas']} product area(s).",
              "These are direct inputs for the product roadmap.", ["gap_mention_rate_pct", "gap_areas"]),
        point("Biggest gap area",
              f"'{top['area']}' accounts for {top['share_pct']}% of gap mentions"
              + (f" (brands: {top['brands']})." if top["brands"] else "."),
              "Validate this gap with product teams; closing it addresses the most-voiced unmet need.",
              ["top_gap_share_pct"]),
    ]
    return {"kpis": kpis, "rows": rows, "insights": insights,
            "evidence": evidence(r for r in gaps if top["area"] in
                                 ([a.get("theme") for a in r.get("aspects") or []] or ["General / unspecified"]))}


FEATURE_GAP = LibraryModule(
    module_id="feature_gap_analysis",
    name="Feature Gap Analysis",
    category=CAT_PRODUCT_MARKET, domain=DOMAIN_REVIEW,
    summary="Missing features and improvement requests customers ask for, by product area and brand.",
    description="Lists the features customers say are missing or should be improved, grouped by product "
                "area, as an input to the product roadmap.",
    fields=(_F_TEXT,),
    metrics=(
        MetricDef("gap_mention_rate_pct", "Gap mention rate",
                  "Share of reviews stating a missing feature / requested improvement.", "%"),
        MetricDef("gap_areas", "Gap areas", "Distinct product areas with gap mentions."),
        MetricDef("top_gap_share_pct", "Top gap share", "Share of gap mentions in the largest area.", "%"),
        MetricDef("gap_avg_rating", "Avg rating of gap reviews", "Average star rating of reviews with a gap."),
    ),
    template=ReportTemplate(
        kpis=("gap_mention_rate_pct", "gap_areas", "top_gap_share_pct", "gap_avg_rating"),
        table_title="Feature gaps by product area",
        table_columns=(("area", "Product area"), ("requests", "Mentions"), ("share_pct", "Share of gaps %"),
                       ("brands", "Brands"), ("negative_pct", "Neg %"), ("average_rating", "Avg rating")),
        chart_label_key="area", chart_value_key="requests", chart_title="Feature-gap mentions by area"),
    prompt="Identify the features customers say are missing or need improvement. Rank the product areas "
           "by how often gaps are raised, note which brands they concern, and turn the top gaps into "
           "concrete roadmap suggestions grounded in the evidence.",
    compute=_feature_gap,
    method_note="Gaps are detected from request phrasing ('wish it had', 'missing', 'should have', "
                "'doesn't support') and assigned to the review's product-area themes.",
)


# ── packaging_and_unboxing ──────────────────────────────────────────────────

_PACKAGING = compile_terms(("packag*", "packing", "packed", "box", "boxes", "unbox*", "seal*",
                            "wrapping", "wrapped", "bubble wrap", "carton"))
_DAMAGE = compile_terms(("damag*", "broken", "dent*", "crack*", "torn", "tamper*", "scratch*",
                         "open box", "opened box", "already opened", "used product", "missing item*",
                         "missing accessor*", "missing part*", "leak*", "crushed"))


def _packaging(records: list[dict], ctx: dict) -> dict:
    n = len(records)
    pk = _mentions(records, _PACKAGING)
    if not pk:
        raise InsufficientData("no review mentions packaging or unboxing")
    dmg = [r for r in pk if _DAMAGE.search(text_of(r))]
    dmg_ids = {r["review_id"] for r in dmg}
    rows = []
    for platform, seg in sorted(group(pk, lambda r: r.get("platform")).items(), key=lambda kv: -len(kv[1])):
        d = sum(1 for r in seg if r["review_id"] in dmg_ids)
        st = sentiment_stats(seg)
        rows.append({"platform": platform, "mentions": len(seg), "damage_reports": d,
                     "damage_pct": pct(d, len(seg)), **st})
    st = sentiment_stats(pk)
    kpis = {"packaging_mention_rate_pct": pct(len(pk), n), "packaging_net_sentiment": st["net_sentiment"],
            "damage_rate_pct": pct(len(dmg), len(pk)), "damage_reports": len(dmg)}
    insights = [point(
        "Packaging experience",
        f"{kpis['packaging_mention_rate_pct']}% of reviews mention packaging or unboxing; net sentiment "
        f"on those is {st['net_sentiment']}.",
        "First impressions at unboxing colour the whole product rating.",
        ["packaging_mention_rate_pct", "packaging_net_sentiment"])]
    if dmg:
        worst = max(rows, key=lambda r: (r["damage_pct"], r["mentions"]))
        insights.append(point(
            "Damage & tampering",
            f"{kpis['damage_rate_pct']}% of packaging mentions ({len(dmg)}) report damage, missing items or "
            f"tampering; highest on {worst['platform']} ({worst['damage_pct']}%).",
            "Raise packaging standards with the fulfilment partner of the worst channel.",
            ["damage_rate_pct", "damage_reports"]))
    rows.sort(key=lambda r: -r["damage_pct"])
    return {"kpis": kpis, "rows": rows, "insights": insights, "evidence": evidence(dmg or pk)}


PACKAGING = LibraryModule(
    module_id="packaging_and_unboxing",
    name="Packaging & Unboxing",
    category=CAT_EXPERIENCE, domain=DOMAIN_REVIEW,
    summary="Packaging mentions, unboxing sentiment and damage / missing-item / tampering rate by channel.",
    description="Measures how packaging and the unboxing moment are perceived, and how often products "
                "arrive damaged, opened or incomplete on each channel.",
    fields=(_F_TEXT, _F_PLATFORM),
    metrics=(
        MetricDef("packaging_mention_rate_pct", "Packaging mentions", "Share of reviews mentioning packaging.", "%"),
        MetricDef("packaging_net_sentiment", "Packaging net sent.", "Net sentiment of packaging mentions."),
        MetricDef("damage_rate_pct", "Damage rate",
                  "Share of packaging mentions reporting damage, tampering or missing items.", "%"),
        MetricDef("damage_reports", "Damage reports", "Reviews reporting damage/tampering/missing items."),
    ),
    template=ReportTemplate(
        kpis=("packaging_mention_rate_pct", "packaging_net_sentiment", "damage_rate_pct", "damage_reports"),
        table_title="Packaging by channel",
        table_columns=(("platform", "Platform"), ("mentions", "Mentions"), ("damage_reports", "Damage reports"),
                       ("damage_pct", "Damage %"), ("net_sentiment", "Net sent."), ("average_rating", "Avg rating")),
        chart_label_key="platform", chart_value_key="damage_pct",
        chart_title="Damage rate of packaging mentions by platform", chart_unit="%"),
    prompt="Analyse packaging and unboxing feedback: overall sentiment, the rate of damaged, opened or "
           "incomplete deliveries, and which channels are worst. Separate packaging design issues from "
           "logistics damage where the evidence allows, and recommend fixes.",
    compute=_packaging,
)


# ── emerging_trends ─────────────────────────────────────────────────────────

def _emerging(records: list[dict], ctx: dict) -> dict:
    dated = [r for r in records if r.get("date")]
    if len(dated) < 30:
        raise InsufficientData(f"only {len(dated)} dated reviews; 30 needed to compare periods")
    latest = max(r["date"] for r in dated)
    earliest = min(r["date"] for r in dated)
    span = (latest - earliest).days
    window = timedelta(days=max(30, min(90, span // 2)))
    recent = [r for r in dated if r["date"] > latest - window]
    prior = [r for r in dated if latest - 2 * window < r["date"] <= latest - window]
    if len(recent) < 10 or len(prior) < 10:
        raise InsufficientData(f"too few reviews per period (recent {len(recent)}, prior {len(prior)}; "
                               "10 each needed)")

    def themes(rows):
        out: dict[str, list[dict]] = {}
        for r in rows:
            for a in r.get("aspects") or []:
                if a.get("theme"):
                    out.setdefault(a["theme"], []).append(r)
        return out

    rt, pt = themes(recent), themes(prior)
    rows = []
    for theme in set(rt) | set(pt):
        rc, pc = len(rt.get(theme, [])), len(pt.get(theme, []))
        rs, ps = pct(rc, len(recent)), pct(pc, len(prior))
        rows.append({"theme": theme, "prior_mentions": pc, "recent_mentions": rc,
                     "prior_share_pct": ps, "recent_share_pct": rs, "change_pp": round(rs - ps, 1),
                     "recent_net_sentiment": sentiment_stats(rt.get(theme, []))["net_sentiment"] if rc else None})
    rows.sort(key=lambda r: -r["change_pp"])
    emerging = [r for r in rows if r["change_pp"] >= 2.0 and r["recent_mentions"] >= 3]
    fading = [r for r in rows if r["change_pp"] <= -2.0]
    top = rows[0]
    kpis = {"themes_tracked": len(rows), "emerging_themes": len(emerging), "fading_themes": len(fading),
            "top_rise_pp": top["change_pp"]}
    period = (f"the last {window.days} days to {latest.isoformat()} vs the {window.days} days before")
    insights = [point(
        "Fastest-rising theme",
        f"'{top['theme']}' rose from {top['prior_share_pct']}% to {top['recent_share_pct']}% of reviews "
        f"(+{top['change_pp']} pp) comparing {period}.",
        "Check whether the rise is driven by praise or by a new problem (see recent net sentiment).",
        ["top_rise_pp"]),
        point("Emerging vs fading",
              f"{len(emerging)} theme(s) are gaining share (≥2 pp) and {len(fading)} are fading.",
              None, ["emerging_themes", "fading_themes"])]
    ev = [r for r in recent if any(a.get("theme") == top["theme"] for a in r.get("aspects") or [])]
    return {"kpis": kpis, "rows": rows, "insights": insights, "evidence": evidence(ev),
            "notes": [f"Periods compared: {period}."]}


EMERGING = LibraryModule(
    module_id="emerging_trends",
    name="Emerging Trends",
    category=CAT_PRODUCT_MARKET, domain=DOMAIN_REVIEW,
    summary="Themes gaining or losing share of the conversation: recent period vs the period before.",
    description="Spots topics that are quickly gaining (or losing) attention in reviews, before they "
                "show up in overall scores.",
    fields=(_F_TEXT, _F_DATE),
    metrics=(
        MetricDef("themes_tracked", "Themes tracked", "Themes mentioned in either period."),
        MetricDef("emerging_themes", "Emerging themes", "Themes whose share rose by 2+ percentage points."),
        MetricDef("fading_themes", "Fading themes", "Themes whose share fell by 2+ percentage points."),
        MetricDef("top_rise_pp", "Top rise", "Largest share increase of any theme, in percentage points.", "pp"),
    ),
    template=ReportTemplate(
        kpis=("themes_tracked", "emerging_themes", "fading_themes", "top_rise_pp"),
        table_title="Theme share: recent vs prior period",
        table_columns=(("theme", "Theme"), ("prior_mentions", "Prior"), ("recent_mentions", "Recent"),
                       ("prior_share_pct", "Prior share %"), ("recent_share_pct", "Recent share %"),
                       ("change_pp", "Change (pp)"), ("recent_net_sentiment", "Recent net sent.")),
        chart_label_key="theme", chart_value_key="change_pp",
        chart_title="Change in share of reviews (pp)", chart_unit="pp"),
    prompt="Identify emerging and fading themes by comparing the recent period with the one before. "
           "Explain which rising themes are positive momentum and which are new problems (using recent "
           "net sentiment), and which deserve monitoring. Treat small counts as directional.",
    compute=_emerging,
    method_note="Theme shares are compared between two equal windows ending at the latest review date.",
)


# ── market_share_estimation ─────────────────────────────────────────────────

def _market_share(records: list[dict], ctx: dict) -> dict:
    by_brand = group(records, lambda r: r.get("brand"))
    if not by_brand:
        raise InsufficientData("no review is linked to a brand")
    total_reviews = sum(len(v) for v in by_brand.values())
    products = {b: {r.get("product_id") for r in seg} for b, seg in by_brand.items()}
    total_products = sum(len(p) for p in products.values())
    rows = []
    for brand, seg in by_brand.items():
        rs, ps = pct(len(seg), total_reviews), pct(len(products[brand]), total_products)
        st = sentiment_stats(seg)
        rows.append({"brand": brand, "reviews": len(seg), "review_share_pct": rs,
                     "products": len(products[brand]), "product_share_pct": ps,
                     "estimated_share_pct": round((rs + ps) / 2, 1),
                     "net_sentiment": st["net_sentiment"], "average_rating": st["average_rating"]})
    rows.sort(key=lambda r: -r["estimated_share_pct"])
    hhi = round(sum(r["estimated_share_pct"] ** 2 for r in rows))
    leader = rows[0]
    kpis = {"brands": len(rows), "leader_share_pct": leader["estimated_share_pct"],
            "top3_share_pct": round(sum(r["estimated_share_pct"] for r in rows[:3]), 1),
            "concentration_hhi": hhi}
    level = "highly concentrated" if hhi > 2500 else "moderately concentrated" if hhi > 1500 else "competitive"
    insights = [point(
        "Estimated leader",
        f"{leader['brand']} leads with an estimated {leader['estimated_share_pct']}% share "
        f"({leader['review_share_pct']}% of review volume, {leader['product_share_pct']}% of products).",
        None, ["leader_share_pct"]),
        point("Market structure",
              f"The top 3 brands hold {kpis['top3_share_pct']}% of the estimated share; HHI {hhi} "
              f"indicates a {level} field.",
              "In concentrated fields, challengers need clear differentiation rather than price alone.",
              ["top3_share_pct", "concentration_hhi"])]
    return {"kpis": kpis, "rows": rows, "insights": insights, "evidence": []}


MARKET_SHARE = LibraryModule(
    module_id="market_share_estimation",
    name="Market Share Estimation",
    category=CAT_PRODUCT_MARKET, domain=DOMAIN_REVIEW,
    summary="Estimated brand share from review volume and product presence, with concentration (HHI).",
    description="Estimates each brand's relative market presence and how concentrated the competitive "
                "field is.",
    fields=(_F_BRAND,),
    metrics=(
        MetricDef("brands", "Brands", "Brands in scope."),
        MetricDef("leader_share_pct", "Leader share", "Estimated share of the leading brand.", "%"),
        MetricDef("top3_share_pct", "Top-3 share", "Combined estimated share of the top 3 brands.", "%"),
        MetricDef("concentration_hhi", "Concentration (HHI)",
                  "Herfindahl-Hirschman index of estimated shares (0-10,000)."),
    ),
    template=ReportTemplate(
        kpis=("brands", "leader_share_pct", "top3_share_pct", "concentration_hhi"),
        table_title="Estimated share by brand",
        table_columns=(("brand", "Brand"), ("reviews", "Reviews"), ("review_share_pct", "Review share %"),
                       ("products", "Products"), ("product_share_pct", "Product share %"),
                       ("estimated_share_pct", "Est. share %"), ("net_sentiment", "Net sent."),
                       ("average_rating", "Avg rating")),
        chart_label_key="brand", chart_value_key="estimated_share_pct",
        chart_title="Estimated share by brand", chart_unit="%"),
    prompt="Estimate relative market presence by brand from the review-volume and product-presence "
           "shares provided. Describe the leader, challengers and market concentration, and always "
           "state that these are proxies, not sales figures.",
    compute=_market_share,
    method_note="Estimated share = average of the brand's share of review volume and share of distinct "
                "products reviewed. It is a presence proxy, not sales or revenue share.",
)


# ── delivery_speed_analysis ─────────────────────────────────────────────────

_DELIVERY = compile_terms(("deliver*", "shipping", "shipped", "courier", "arriv*", "dispatch*", "parcel"))
_FAST = compile_terms(("fast", "quick*", "early", "on time", "before time", "ahead of time", "same day",
                       "next day", "next-day", "prompt*", "speedy", "super fast", "within a day"))
_SLOW = compile_terms(("late", "delay*", "slow", "took long", "too long", "not delivered", "still waiting",
                       "never arrived", "never received", "postpone*", "reschedul*", "weeks to"))
_DAYS = re.compile(r"\b(?:in|within|took|after)\s+(\d{1,2})\s+days?\b", re.IGNORECASE)


def _delivery(records: list[dict], ctx: dict) -> dict:
    n = len(records)
    dl = _mentions(records, _DELIVERY)
    if not dl:
        raise InsufficientData("no review mentions delivery or shipping")
    fast_ids = {r["review_id"] for r in dl if _FAST.search(text_of(r))}
    slow_ids = {r["review_id"] for r in dl if _SLOW.search(text_of(r))}
    days = [int(m.group(1)) for r in dl for m in [_DAYS.search(text_of(r))] if m]
    rows = []
    for platform, seg in sorted(group(dl, lambda r: r.get("platform")).items(), key=lambda kv: -len(kv[1])):
        f = sum(1 for r in seg if r["review_id"] in fast_ids)
        s = sum(1 for r in seg if r["review_id"] in slow_ids)
        seg_days = [int(m.group(1)) for r in seg for m in [_DAYS.search(text_of(r))] if m]
        rows.append({"platform": platform, "mentions": len(seg), "fast_pct": pct(f, len(seg)),
                     "slow_pct": pct(s, len(seg)), "speed_score": round(pct(f, len(seg)) - pct(s, len(seg)), 1),
                     "stated_days": avg(seg_days, 1),
                     "net_sentiment": sentiment_stats(seg)["net_sentiment"]})
    kpis = {"delivery_mention_rate_pct": pct(len(dl), n), "fast_pct": pct(len(fast_ids), len(dl)),
            "slow_pct": pct(len(slow_ids), len(dl)),
            "speed_score": round(pct(len(fast_ids), len(dl)) - pct(len(slow_ids), len(dl)), 1),
            "avg_stated_days": avg(days, 1)}
    insights = [point(
        "Delivery speed perception",
        f"{kpis['delivery_mention_rate_pct']}% of reviews talk about delivery; {kpis['fast_pct']}% of those "
        f"praise speed and {kpis['slow_pct']}% complain about delays (speed score {kpis['speed_score']}).",
        "Delivery speed is a channel lever: share these results with the retailer/logistics partner.",
        ["delivery_mention_rate_pct", "fast_pct", "slow_pct", "speed_score"])]
    sized = [r for r in rows if r["mentions"] >= 5]
    if len(sized) > 1:
        worst = min(sized, key=lambda r: r["speed_score"])
        insights.append(point(
            "Slowest channel",
            f"{worst['platform']} has the lowest speed score ({worst['speed_score']}; "
            f"{worst['slow_pct']}% delay mentions).", None, ["speed_score"]))
    if days:
        insights.append(point("Stated delivery time",
                              f"Where reviewers state it, delivery took {kpis['avg_stated_days']} days on average "
                              f"({len(days)} reviews).", None, ["avg_stated_days"]))
    rows.sort(key=lambda r: r["speed_score"])
    return {"kpis": kpis, "rows": rows, "insights": insights,
            "evidence": evidence(r for r in dl if r["review_id"] in slow_ids)}


DELIVERY = LibraryModule(
    module_id="delivery_speed_analysis",
    name="Delivery Speed Analysis",
    category=CAT_EXPERIENCE, domain=DOMAIN_REVIEW,
    summary="Delivery mentions, fast vs delayed share, stated delivery days and speed score per channel.",
    description="Shows how customers experience delivery speed on each channel and where delays hurt "
                "satisfaction.",
    fields=(_F_TEXT, _F_PLATFORM),
    metrics=(
        MetricDef("delivery_mention_rate_pct", "Delivery mentions", "Share of reviews mentioning delivery.", "%"),
        MetricDef("fast_pct", "Fast delivery", "Share of delivery mentions praising speed.", "%"),
        MetricDef("slow_pct", "Delayed delivery", "Share of delivery mentions reporting delays.", "%"),
        MetricDef("speed_score", "Speed score", "Fast % minus delayed %."),
        MetricDef("avg_stated_days", "Avg stated days", "Average delivery days where a review states it.", "days"),
    ),
    template=ReportTemplate(
        kpis=("delivery_mention_rate_pct", "fast_pct", "slow_pct", "speed_score"),
        table_title="Delivery speed by platform",
        table_columns=(("platform", "Platform"), ("mentions", "Mentions"), ("fast_pct", "Fast %"),
                       ("slow_pct", "Delayed %"), ("speed_score", "Speed score"),
                       ("stated_days", "Stated days"), ("net_sentiment", "Net sent.")),
        chart_label_key="platform", chart_value_key="speed_score", chart_title="Delivery speed score by platform"),
    prompt="Analyse delivery speed as customers describe it: share of fast vs delayed experiences, the "
           "delivery times they state, and which channels underperform. Attribute delays to the channel "
           "or logistics partner, not the product brand, unless the evidence says otherwise.",
    compute=_delivery,
    method_note="Speed is read from review wording ('fast', 'on time', 'delayed', 'took 9 days'); "
                "scraped orders carry no shipment timestamps.",
)


REVIEW_MODULES = (AUDIENCE, GEOGRAPHY, JOURNEY, RETENTION, FEATURE_GAP, PACKAGING, EMERGING,
                  MARKET_SHARE, DELIVERY)
