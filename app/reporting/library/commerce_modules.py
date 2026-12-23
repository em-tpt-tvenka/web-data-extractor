"""Library modules computed from product listings (pricing domain).

Each record is one listing as produced by ``PriceDataService.fetch``:
``group_key, platform, product_id, product_name, brand, category, seller,
current_price, final_effective_price, original_price, discount_percentage,
availability_status, in_stock, image_count, has_description,
highlight_count, spec_count, warranty_months, warranty_type,
is_promotional, average_rating, total_ratings``.
"""

from __future__ import annotations

from app.reporting.library.base import (
    DOMAIN_PRICING,
    FieldRequirement,
    InsufficientData,
    LibraryModule,
    MetricDef,
    ReportTemplate,
    avg,
    group,
    median,
    pct,
    point,
)

CAT_DIGITAL_SHELF = "lib_digital_shelf"

_F_BRAND = FieldRequirement("brand", "Brand", "products.brand", 30)
_F_PLATFORM = FieldRequirement("platform", "Platform", "products.platform", 50)
_F_PRICE = FieldRequirement("final_effective_price", "Effective selling price", "products.current_price", 50)


def _num(v) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _in_stock(listing: dict) -> bool | None:
    if listing.get("in_stock") is not None:
        return bool(listing["in_stock"])
    status = str(listing.get("availability_status") or "").lower()
    if not status:
        return None
    return not any(w in status for w in ("out", "unavailable", "sold", "discontinued"))


# ── share_of_search ─────────────────────────────────────────────────────────

def _share_of_search(records: list[dict], ctx: dict) -> dict:
    by_brand = group(records, lambda r: r.get("brand"))
    if not by_brand:
        raise InsufficientData("no listing carries a brand")
    total = sum(len(v) for v in by_brand.values())
    by_platform = group(records, lambda r: r.get("platform"))
    platform_leader: dict[str, str] = {}
    for platform, seg in by_platform.items():
        counts = group(seg, lambda r: r.get("brand"))
        if counts:
            platform_leader[platform] = max(counts.items(), key=lambda kv: len(kv[1]))[0]
    rows = []
    for brand, seg in by_brand.items():
        per_platform = {}
        for platform, pseg in by_platform.items():
            branded = [r for r in pseg if r.get("brand")]
            per_platform[platform] = pct(sum(1 for r in branded if r.get("brand") == brand), len(branded))
        best = max(per_platform.items(), key=lambda kv: kv[1]) if per_platform else (None, 0.0)
        rows.append({"brand": brand, "listings": len(seg), "share_pct": pct(len(seg), total),
                     "platforms": len({r.get("platform") for r in seg}),
                     "best_platform": best[0], "best_platform_share_pct": best[1],
                     "platforms_led": sum(1 for b in platform_leader.values() if b == brand)})
    rows.sort(key=lambda r: -r["share_pct"])
    leader = rows[0]
    kpis = {"brands_found": len(rows), "leader_share_pct": leader["share_pct"],
            "platforms": len(by_platform), "leader_platforms_led": leader["platforms_led"]}
    insights = [point(
        "Digital shelf leader",
        f"{leader['brand']} holds {leader['share_pct']}% of the {total} branded listings found and leads on "
        f"{leader['platforms_led']} of {len(by_platform)} platform(s).",
        "Brands below the leader's share are less likely to be seen in category searches.",
        ["leader_share_pct", "leader_platforms_led"])]
    if len(rows) > 1:
        r2 = rows[1]
        insights.append(point(
            "Closest challenger",
            f"{r2['brand']} follows with {r2['share_pct']}%; its strongest platform is {r2['best_platform']} "
            f"({r2['best_platform_share_pct']}% of that platform's branded listings).",
            None, ["brands_found"]))
    return {"kpis": kpis, "rows": rows, "insights": insights}


SHARE_OF_SEARCH = LibraryModule(
    module_id="share_of_search",
    name="Share of Search (Digital Shelf)",
    category=CAT_DIGITAL_SHELF, domain=DOMAIN_PRICING,
    summary="Each brand's share of the product listings found in platform searches, overall and per platform.",
    description="Shows how visible each brand is on the digital shelf: what share of the listings shoppers "
                "find on each platform belong to it.",
    fields=(_F_BRAND, _F_PLATFORM),
    metrics=(
        MetricDef("brands_found", "Brands found", "Distinct brands among the listings."),
        MetricDef("leader_share_pct", "Leader share", "Leading brand's share of branded listings.", "%"),
        MetricDef("platforms", "Platforms", "Platforms in scope."),
        MetricDef("leader_platforms_led", "Platforms led by leader",
                  "Platforms where the leading brand has the most listings."),
    ),
    template=ReportTemplate(
        kpis=("brands_found", "leader_share_pct", "platforms", "leader_platforms_led"),
        table_title="Share of listings by brand",
        table_columns=(("brand", "Brand"), ("listings", "Listings"), ("share_pct", "Share %"),
                       ("platforms", "Platforms"), ("best_platform", "Strongest platform"),
                       ("best_platform_share_pct", "Share there %"), ("platforms_led", "Platforms led")),
        chart_label_key="brand", chart_value_key="share_pct", chart_title="Share of listings by brand",
        chart_unit="%"),
    prompt="Assess each brand's visibility on the digital shelf from its share of listings found per "
           "platform. Identify the leader, challengers and platforms where a brand is under-represented, "
           "and recommend where to increase listing presence.",
    compute=_share_of_search,
    method_note="Share of the listings captured by the search-based scrapers. Keyword ranking positions "
                "are not collected, so this is share of listings found, not ranked search share.",
)


# ── buy_box_analysis ────────────────────────────────────────────────────────

def _buy_box(records: list[dict], ctx: dict) -> dict:
    groups = group(records, lambda r: r.get("group_key"))
    contested = {k: [r for r in v if _num(r.get("final_effective_price"))]
                 for k, v in groups.items()}
    contested = {k: v for k, v in contested.items() if len(v) >= 2}
    if not contested:
        raise InsufficientData("no product has two or more priced offers to compare "
                               "(offers are matched by canonical product id or brand + model)")
    stats: dict[str, dict] = {}
    for offers in contested.values():
        eligible = [o for o in offers if _in_stock(o) is not False] or offers
        winner = min(eligible, key=lambda o: (_num(o["final_effective_price"]), -(_num(o.get("seller_rating")) or 0)))
        win_price = _num(winner["final_effective_price"])
        for o in offers:
            key = f"{o.get('seller') or 'unknown'} ({o.get('platform')})"
            s = stats.setdefault(key, {"seller": key, "offers": 0, "wins": 0, "gaps": [], "oos": 0})
            s["offers"] += 1
            if _in_stock(o) is False:
                s["oos"] += 1
            if o is winner:
                s["wins"] += 1
            elif win_price:
                s["gaps"].append(pct(_num(o["final_effective_price"]) - win_price, win_price))
    rows = [{"seller": s["seller"], "offers": s["offers"], "wins": s["wins"],
             "win_rate_pct": pct(s["wins"], s["offers"]), "avg_gap_pct": avg(s["gaps"], 1),
             "out_of_stock": s["oos"]} for s in stats.values()]
    rows.sort(key=lambda r: (-r["wins"], -r["win_rate_pct"]))
    top = rows[0]
    gaps = [g for s in stats.values() for g in s["gaps"]]
    kpis = {"contested_products": len(contested), "distinct_winners": sum(1 for r in rows if r["wins"]),
            "top_winner_share_pct": pct(top["wins"], len(contested)), "avg_loss_gap_pct": avg(gaps, 1)}
    insights = [point(
        "Buy-box holder",
        f"{top['seller']} wins {top['wins']} of {len(contested)} contested products "
        f"({kpis['top_winner_share_pct']}%).",
        "The buy-box holder captures most of the conversion on multi-offer products.",
        ["contested_products", "top_winner_share_pct"])]
    if gaps:
        insights.append(point(
            "Price gap of losing offers",
            f"Losing offers are priced on average {kpis['avg_loss_gap_pct']}% above the winning price.",
            "Small gaps can be closed with price-matching or coupons; large gaps need a cost review.",
            ["avg_loss_gap_pct"]))
    return {"kpis": kpis, "rows": rows, "insights": insights}


BUY_BOX = LibraryModule(
    module_id="buy_box_analysis",
    name="Buy Box Analysis",
    category=CAT_DIGITAL_SHELF, domain=DOMAIN_PRICING,
    summary="Which seller wins each multi-offer product (lowest in-stock effective price), win rates and "
            "price gaps of losing offers.",
    description="Shows which sellers win the buy box on products offered by several sellers, and how far "
                "behind the others are on price.",
    fields=(_F_PRICE, FieldRequirement("seller", "Seller", "retailers.seller.seller_name", 50)),
    metrics=(
        MetricDef("contested_products", "Contested products", "Products with two or more priced offers."),
        MetricDef("distinct_winners", "Distinct winners", "Sellers winning at least one product."),
        MetricDef("top_winner_share_pct", "Top winner share", "Share of contested products won by the top seller.", "%"),
        MetricDef("avg_loss_gap_pct", "Avg losing gap", "Average % a losing offer is priced above the winner.", "%"),
    ),
    template=ReportTemplate(
        kpis=("contested_products", "distinct_winners", "top_winner_share_pct", "avg_loss_gap_pct"),
        table_title="Buy-box results by seller",
        table_columns=(("seller", "Seller (platform)"), ("offers", "Offers"), ("wins", "Wins"),
                       ("win_rate_pct", "Win rate %"), ("avg_gap_pct", "Avg gap to winner %"),
                       ("out_of_stock", "Out of stock")),
        chart_label_key="seller", chart_value_key="win_rate_pct", chart_title="Buy-box win rate by seller",
        chart_unit="%"),
    prompt="Analyse buy-box competition on products offered by several sellers: who wins, how often, and "
           "how far the losing offers are from the winning price. Recommend pricing or stock actions per "
           "seller, noting that real platform algorithms also weigh fulfilment and seller ratings.",
    compute=_buy_box,
    method_note="Buy box simulated as the in-stock offer with the lowest effective price (ties: higher "
                "seller rating). Platform algorithms also weigh fulfilment and seller metrics.",
)


# ── content_compliance ──────────────────────────────────────────────────────

_CHECKS = (
    ("Title length 30-200 chars", lambda r: 30 <= (r.get("title_length") or 0) <= 200),
    ("3+ images", lambda r: (r.get("image_count") or 0) >= 3),
    ("Description present", lambda r: bool(r.get("has_description"))),
    ("Bullets or specs", lambda r: (r.get("highlight_count") or 0) >= 3 or (r.get("spec_count") or 0) >= 5),
    ("Brand stated", lambda r: bool(r.get("brand"))),
    ("Warranty stated", lambda r: bool(r.get("warranty_months") or r.get("warranty_type"))),
    ("Category mapped", lambda r: bool(r.get("category"))),
)


def _content(records: list[dict], ctx: dict) -> dict:
    def score(r):
        return [name for name, check in _CHECKS if not check(r)]

    fails = {id(r): score(r) for r in records}
    scores = {id(r): pct(len(_CHECKS) - len(fails[id(r)]), len(_CHECKS)) for r in records}
    rows = []
    for platform, seg in sorted(group(records, lambda r: r.get("platform")).items(), key=lambda kv: -len(kv[1])):
        miss: dict[str, int] = {}
        for r in seg:
            for name in fails[id(r)]:
                miss[name] = miss.get(name, 0) + 1
        worst = max(miss.items(), key=lambda kv: kv[1]) if miss else (None, 0)
        rows.append({"platform": platform, "listings": len(seg),
                     "avg_score_pct": avg((scores[id(r)] for r in seg), 1),
                     "compliant_pct": pct(sum(1 for r in seg if scores[id(r)] >= 80), len(seg)),
                     "most_missed": f"{worst[0]} ({pct(worst[1], len(seg))}% fail)" if worst[0] else "—"})
    check_fail = {name: pct(sum(1 for r in records if name in fails[id(r)]), len(records)) for name, _ in _CHECKS}
    worst_check = max(check_fail.items(), key=lambda kv: kv[1])
    kpis = {"listings_checked": len(records), "avg_content_score_pct": avg(scores.values(), 1),
            "compliant_pct": pct(sum(1 for s in scores.values() if s >= 80), len(records)),
            "top_gap_fail_pct": worst_check[1]}
    rows.sort(key=lambda r: r["avg_score_pct"] or 0)
    insights = [point(
        "Listing content quality",
        f"Listings score {kpis['avg_content_score_pct']}% on average against {len(_CHECKS)} content checks; "
        f"{kpis['compliant_pct']}% meet the 80% bar.",
        "Complete listings convert better and rank higher in platform search.",
        ["avg_content_score_pct", "compliant_pct"]),
        point("Most common gap",
              f"'{worst_check[0]}' fails on {worst_check[1]}% of listings.",
              "Fix this attribute across the catalogue first: it is the widest-reaching improvement.",
              ["top_gap_fail_pct"])]
    if rows:
        insights.append(point(
            "Weakest platform",
            f"{rows[0]['platform']} has the lowest average content score ({rows[0]['avg_score_pct']}%); "
            f"most missed: {rows[0]['most_missed']}.", None, ["avg_content_score_pct"]))
    return {"kpis": kpis, "rows": rows, "insights": insights,
            "notes": ["Checks: " + "; ".join(name for name, _ in _CHECKS) + ". Score = checks passed / "
                      f"{len(_CHECKS)}; compliant = score ≥ 80%."]}


CONTENT = LibraryModule(
    module_id="content_compliance",
    name="Content Compliance",
    category=CAT_DIGITAL_SHELF, domain=DOMAIN_PRICING,
    summary="Listing content score against 7 checks (title, images, description, bullets/specs, brand, "
            "warranty, category) by platform.",
    description="Audits product-page completeness on every platform and shows which content gaps are most "
                "common.",
    fields=(FieldRequirement("product_name", "Product title", "products.title", 50),),
    metrics=(
        MetricDef("listings_checked", "Listings checked", "Listings audited."),
        MetricDef("avg_content_score_pct", "Avg content score", "Average share of checks passed.", "%"),
        MetricDef("compliant_pct", "Compliant listings", "Share of listings passing 80%+ of checks.", "%"),
        MetricDef("top_gap_fail_pct", "Top gap failure", "Failure rate of the most-missed check.", "%"),
    ),
    template=ReportTemplate(
        kpis=("listings_checked", "avg_content_score_pct", "compliant_pct", "top_gap_fail_pct"),
        table_title="Content compliance by platform",
        table_columns=(("platform", "Platform"), ("listings", "Listings"), ("avg_score_pct", "Avg score %"),
                       ("compliant_pct", "Compliant %"), ("most_missed", "Most missed check")),
        chart_label_key="platform", chart_value_key="avg_score_pct",
        chart_title="Average content score by platform", chart_unit="%"),
    prompt="Audit listing content quality across platforms. Report the average content score, the share "
           "of compliant listings, the most common gaps and the weakest platforms, and give a prioritised "
           "content fix list.",
    compute=_content,
)


# ── assortment_analysis ─────────────────────────────────────────────────────

def _assortment(records: list[dict], ctx: dict) -> dict:
    by_brand = group(records, lambda r: r.get("brand"))
    if not by_brand:
        raise InsufficientData("no listing carries a brand")
    platforms_of = {k: {r.get("platform") for r in v} for k, v in group(records, lambda r: r.get("group_key")).items()}
    rows = []
    for brand, seg in by_brand.items():
        products = {r.get("group_key") for r in seg}
        prices = [_num(r.get("final_effective_price")) for r in seg]
        rows.append({"brand": brand, "products": len(products), "listings": len(seg),
                     "categories": len({r.get("category") for r in seg if r.get("category")}),
                     "platforms": len({r.get("platform") for r in seg}),
                     "exclusive_pct": pct(sum(1 for p in products if len(platforms_of.get(p, ())) == 1), len(products)),
                     "price_min": min((p for p in prices if p), default=None),
                     "price_median": median(prices),
                     "price_max": max((p for p in prices if p), default=None)})
    rows.sort(key=lambda r: -r["products"])
    all_products = set(platforms_of)
    kpis = {"products": len(all_products), "brands": len(rows),
            "categories": len({r.get("category") for r in records if r.get("category")}),
            "avg_platforms_per_product": avg((len(v) for v in platforms_of.values()), 2),
            "single_platform_pct": pct(sum(1 for v in platforms_of.values() if len(v) == 1), len(all_products))}
    widest = rows[0]
    insights = [point(
        "Range breadth",
        f"{widest['brand']} has the widest range ({widest['products']} products across "
        f"{widest['categories']} categor{'y' if widest['categories'] == 1 else 'ies'}).",
        None, ["products", "brands"]),
        point("Channel coverage",
              f"Products are listed on {kpis['avg_platforms_per_product']} platform(s) on average; "
              f"{kpis['single_platform_pct']}% are found on only one platform.",
              "Single-platform products are exposed to that channel's pricing and stock decisions.",
              ["avg_platforms_per_product", "single_platform_pct"])]
    return {"kpis": kpis, "rows": rows, "insights": insights}


ASSORTMENT = LibraryModule(
    module_id="assortment_analysis",
    name="Assortment Analysis",
    category=CAT_DIGITAL_SHELF, domain=DOMAIN_PRICING,
    summary="Range breadth per brand: products, categories, platform coverage, exclusivity and price band.",
    description="Compares the breadth and channel coverage of each brand's range and the price band it "
                "competes in.",
    fields=(_F_BRAND, FieldRequirement("category", "Category", "products.category", 30)),
    metrics=(
        MetricDef("products", "Products", "Distinct products (grouped across platforms)."),
        MetricDef("brands", "Brands", "Brands in scope."),
        MetricDef("categories", "Categories", "Distinct categories."),
        MetricDef("avg_platforms_per_product", "Platforms per product", "Average platforms a product is listed on."),
        MetricDef("single_platform_pct", "Single-platform products",
                  "Share of products found on only one platform.", "%"),
    ),
    template=ReportTemplate(
        kpis=("products", "brands", "avg_platforms_per_product", "single_platform_pct"),
        table_title="Assortment by brand",
        table_columns=(("brand", "Brand"), ("products", "Products"), ("listings", "Listings"),
                       ("categories", "Categories"), ("platforms", "Platforms"),
                       ("exclusive_pct", "Single-platform %"), ("price_min", "Min price"),
                       ("price_median", "Median price"), ("price_max", "Max price")),
        chart_label_key="brand", chart_value_key="products", chart_title="Products by brand"),
    prompt="Compare brand assortments: range breadth, category coverage, how widely products are "
           "distributed across platforms and the price bands brands occupy. Highlight gaps in range or "
           "distribution and where a brand is over-dependent on one channel.",
    compute=_assortment,
)


# ── margin_and_profitability ────────────────────────────────────────────────

def _margin(records: list[dict], ctx: dict) -> dict:
    priced = [r for r in records if _num(r.get("original_price")) and _num(r.get("final_effective_price"))]
    if not priced:
        raise InsufficientData("no listing has both an original (MRP) and an effective price")

    def realization(r):
        return pct(_num(r["final_effective_price"]), _num(r["original_price"]))

    def offer_extra(r):
        cur = _num(r.get("current_price"))
        fin = _num(r.get("final_effective_price"))
        return pct(cur - fin, cur) if cur and fin and cur > fin else 0.0

    rows = []
    for brand, seg in group(priced, lambda r: r.get("brand") or "Unbranded").items():
        rows.append({"brand": brand, "listings": len(seg),
                     "avg_discount_pct": avg((_num(r.get("discount_percentage")) for r in seg), 1),
                     "price_realization_pct": avg((realization(r) for r in seg), 1),
                     "offer_extra_pct": avg((offer_extra(r) for r in seg), 1),
                     "promo_share_pct": pct(sum(1 for r in seg if r.get("is_promotional")), len(seg))})
    rows.sort(key=lambda r: r["price_realization_pct"] or 0)
    deepest = rows[0]
    kpis = {"avg_realization_pct": avg((realization(r) for r in priced), 1),
            "avg_discount_pct": avg((_num(r.get("discount_percentage")) for r in priced), 1),
            "promo_share_pct": pct(sum(1 for r in priced if r.get("is_promotional")), len(priced)),
            "lowest_realization_pct": deepest["price_realization_pct"]}
    insights = [point(
        "Price realization",
        f"Products sell at {kpis['avg_realization_pct']}% of MRP on average after discounts and offers "
        f"({kpis['avg_discount_pct']}% average listed discount).",
        "Every point of realization lost comes straight out of channel and brand margin.",
        ["avg_realization_pct", "avg_discount_pct"]),
        point("Deepest discounter",
              f"{deepest['brand']} realizes the least ({deepest['price_realization_pct']}% of MRP); "
              f"{deepest['promo_share_pct']}% of its listings are on promotion.",
              "Check whether this discount depth is strategic or eroding margin without volume gain.",
              ["lowest_realization_pct"]),
        point("Promotion dependence",
              f"{kpis['promo_share_pct']}% of priced listings carry an active promotion.",
              None, ["promo_share_pct"])]
    return {"kpis": kpis, "rows": rows, "insights": insights}


MARGIN = LibraryModule(
    module_id="margin_and_profitability",
    name="Margin & Profitability Pressure",
    category=CAT_DIGITAL_SHELF, domain=DOMAIN_PRICING,
    summary="Price realization vs MRP, discount depth, extra offer discounts and promotion dependence by brand.",
    description="Shows how much of the list price each brand actually realizes after discounts and offers, "
                "as an indicator of margin pressure.",
    fields=(FieldRequirement("original_price", "Original price (MRP)", "products.original_price", 30), _F_PRICE),
    metrics=(
        MetricDef("avg_realization_pct", "Price realization", "Average effective price as % of MRP.", "%"),
        MetricDef("avg_discount_pct", "Avg discount", "Average listed discount %.", "%"),
        MetricDef("promo_share_pct", "On promotion", "Share of priced listings with an active promotion.", "%"),
        MetricDef("lowest_realization_pct", "Lowest realization", "Price realization of the deepest discounter.", "%"),
    ),
    template=ReportTemplate(
        kpis=("avg_realization_pct", "avg_discount_pct", "promo_share_pct", "lowest_realization_pct"),
        table_title="Margin pressure by brand",
        table_columns=(("brand", "Brand"), ("listings", "Listings"), ("avg_discount_pct", "Avg discount %"),
                       ("price_realization_pct", "Realization % of MRP"), ("offer_extra_pct", "Extra offer %"),
                       ("promo_share_pct", "On promo %")),
        chart_label_key="brand", chart_value_key="price_realization_pct",
        chart_title="Price realization (% of MRP) by brand", chart_unit="%"),
    prompt="Assess margin pressure from pricing: how much of MRP each brand realizes after discounts and "
           "bank/coupon offers, and how dependent it is on promotions. Do not state actual margins or "
           "profit: cost data is not available.",
    compute=_margin,
    method_note="Cost of goods is not scraped, so true margin cannot be computed; price realization "
                "(effective price / MRP) and promotion depth are used as margin-pressure indicators.",
)


COMMERCE_MODULES = (SHARE_OF_SEARCH, BUY_BOX, CONTENT, ASSORTMENT, MARGIN)
