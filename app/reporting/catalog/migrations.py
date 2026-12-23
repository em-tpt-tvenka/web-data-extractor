"""Reporting data migrations (MongoDB has no schema migrations; these are
data migrations recorded in ``reporting_migrations``).

``0001_report_catalog`` moves the module/section catalog that used to be
hardcoded in ``app/reporting/constants.py`` (REVIEW_SECTIONS,
PRICING_SECTIONS, SECTION_INTROS, UNSUPPORTED_SECTIONS) into
``report_modules`` / ``report_sections``, keeping every id, name, intro
sentence and the original order, and backfills ``report_section_configs``
for reports created before the catalog existed (from their stored
``include_sections``).

The seed data below is the migration's own payload, read only while the
migration runs: nothing at runtime falls back to it. Each migration runs once
(its id is recorded); within a run every write is insert-if-missing, so a
crash halfway and a rerun, or two processes starting together, never
duplicate or overwrite a record. Once recorded, a module/section an operator
later deletes is not recreated on the next restart.

``0002_module_library`` adds the module library (app/reporting/library): its
category modules and one section per library analysis, stored unlisted
(``listed: false``). They stay out of the report wizard's list until a user
adds one from the module catalog, which sets ``listed: true``.

Run manually with ``python -m app.reporting.catalog.migrations``; the API
also runs it at startup.
"""

from __future__ import annotations

import asyncio

from app.core.logging import get_logger
from app.reporting.catalog.handlers import (
    DOMAIN_PRICING,
    DOMAIN_REVIEW,
    HANDLER_UNSUPPORTED,
    get_handler,
)
from app.reporting.repositories import REPORTING_MIGRATIONS, REPORTS
from app.reporting.repositories.catalog_repository import (
    ModuleRepository,
    ReportSectionRepository,
    SectionRepository,
)
from app.reporting.utils.report_helpers import now_iso
from app.storage.database import get_db

_log = get_logger("reporting.migrations")

_MIGRATION_ID = "0001_report_catalog"

# (module_id, name, description, domain, display_order)
_MODULES_0001 = [
    ("core_review_insights", "Core review insights",
     "Headline findings, KPIs, brand, sentiment, theme, complaint and risk analysis from reviews.",
     DOMAIN_REVIEW, 10),
    ("social_engagement", "Social & engagement",
     "How social content performs, where the conversation happens and who drives it.",
     DOMAIN_REVIEW, 20),
    ("market_strategy", "Market & strategy",
     "Promotions, after-sales experience, competitive gaps, outlook and press coverage.",
     DOMAIN_REVIEW, 30),
    ("actions", "Actions",
     "Prioritised recommendations drawn from every other section.",
     DOMAIN_REVIEW, 40),
    ("pricing_availability", "Pricing & availability",
     "Prices, stock and seller competitiveness across platforms.",
     DOMAIN_PRICING, 50),
]

# (section_id, module_id, name, description, display_order, featured)
# section_id == handler id for every pre-existing section, so stored
# insights/reports keep matching. Order = the old REVIEW_SECTIONS /
# PRICING_SECTIONS order; names = the old PDF/PPTX headings; descriptions =
# the old SECTION_INTROS sentences.
_SECTIONS_0001 = [
    ("executive_summary", "core_review_insights", "Executive summary",
     "The headline things that changed this period and what to do about each.", 10, True),
    ("kpi_scorecard", "core_review_insights", "KPI scorecard",
     "Where the client stands on the headline KPIs, and which way each is moving.", 20, True),
    ("brand_comparison", "core_review_insights", "Brand comparison",
     "Who is being talked about most, and whether that talk is good or bad.", 30, True),
    ("sentiment_analysis", "core_review_insights", "Sentiment analysis",
     "The trend behind the headline numbers, so one-off spikes aren't mistaken for shifts.", 40, True),
    ("category_analysis", "core_review_insights", "Category & topic insights",
     "Which themes drive conversation, so effort can be pointed at what customers actually discuss.",
     50, False),
    ("topic_analysis", "core_review_insights", "Topic analysis",
     "Which themes drive conversation, so effort can be pointed at what customers actually discuss.",
     60, True),
    ("complaint_analysis", "core_review_insights", "Complaint analysis",
     "Which service or product failures cost the most goodwill.", 70, True),
    ("risk_analysis", "core_review_insights", "Risk & crisis watch",
     "Negative themes growing fast enough to become a reputation issue if left alone.", 80, False),
    ("engagement_kpis", "social_engagement", "Engagement KPIs",
     "How much social engagement the brand's content is actually earning.", 10, False),
    ("social_channel_mix", "social_engagement", "Social channel mix",
     "Where the social conversation is happening, and how each channel performs.", 20, False),
    ("influencer_voice", "social_engagement", "Influencer voice",
     "How much of the conversation comes from influencers and verified accounts.", 30, False),
    ("promotion_analysis", "market_strategy", "Promotion & campaign analysis",
     "How reviews and sentiment respond to active promotions and campaigns.", 10, False),
    ("aftersales_experience", "market_strategy", "After-sales experience (review-derived proxy)",
     "A review-derived proxy for installation, repair, spares and warranty experience.", 20, False),
    ("competitive_white_space", "market_strategy", "Competitive white space",
     "Themes where competitors are winning and the client brand is under-addressed.", 30, False),
    ("next_quarter_outlook", "market_strategy", "Next-quarter outlook",
     "An indicative, trailing-average projection of where the headline numbers are heading.", 40, False),
    ("media_news_coverage", "market_strategy", "Media & news voice",
     "How the press is covering the brand, and whether that coverage is favorable.", 50, False),
    ("recommendations", "actions", "Recommendations",
     "Actions ranked by priority, impact and effort.", 10, True),
    ("price_comparison", "pricing_availability", "Price comparison across platforms & sellers",
     "How the same product is priced across platforms and sellers right now.", 10, True),
    ("availability_analysis", "pricing_availability", "Availability by platform",
     "Where a product is in stock, low, or unavailable across platforms.", 20, True),
    ("seller_comparison", "pricing_availability", "Seller comparison",
     "Which sellers are most price-competitive within a platform.", 30, True),
]

# The old UNSUPPORTED_SECTIONS entry: listed so every report can state the
# gap, inactive so it is never offered or rendered.
_UNSUPPORTED_0001 = [
    ("share_of_voice_social", "social_engagement", "Share of voice (social)",
     "Cross-channel social share of voice.", 90,
     "cross-channel social mention volume (reviews are not social mentions)"),
]


def _section_doc(section_id, module_id, name, description, order, featured) -> dict:
    spec = get_handler(section_id)
    return {
        "section_id": section_id,
        "module_id": module_id,
        "name": name,
        "description": description,
        "display_order": order,
        "handler": section_id,
        "featured": featured,
        "config": {"settings": dict(spec.settings) if spec else {}, "unsupported_reason": None},
        "is_active": True,
    }


async def _migrate_0001() -> dict:
    modules, sections, report_sections = ModuleRepository(), SectionRepository(), ReportSectionRepository()
    counts = {"modules": 0, "sections": 0, "report_sections": 0, "reports": 0}

    for module_id, name, description, domain, order in _MODULES_0001:
        counts["modules"] += await modules.seed({
            "module_id": module_id, "name": name, "description": description,
            "domain": domain, "display_order": order, "is_active": True,
        })

    for row in _SECTIONS_0001:
        counts["sections"] += await sections.seed(_section_doc(*row))
    for section_id, module_id, name, description, order, reason in _UNSUPPORTED_0001:
        counts["sections"] += await sections.seed({
            "section_id": section_id, "module_id": module_id, "name": name,
            "description": description, "display_order": order,
            "handler": HANDLER_UNSUPPORTED, "featured": False,
            "config": {"settings": {}, "unsupported_reason": reason},
            "is_active": False,
        })

    # Backfill existing reports: one config row per stored include_sections
    # entry that is a catalog section, keeping the report's own order.
    module_of = {row[0]: row[1] for row in _SECTIONS_0001}
    cursor = get_db()[REPORTS].find({}, {"include_sections": 1})
    async for report in cursor:
        added = 0
        for order, section_id in enumerate(report.get("include_sections") or []):
            if section_id in module_of:
                added += await report_sections.seed(
                    report["_id"], section_id, module_of[section_id], (order + 1) * 10)
        counts["report_sections"] += added
        counts["reports"] += bool(added)
    return counts


async def _migrate_0002() -> dict:
    from app.reporting.library import LIBRARY, LIBRARY_CATEGORIES  # noqa: PLC0415

    modules, sections = ModuleRepository(), SectionRepository()
    counts = {"modules": 0, "sections": 0}
    for module_id, name, description, domain, order in LIBRARY_CATEGORIES:
        counts["modules"] += await modules.seed({
            "module_id": module_id, "name": name, "description": description,
            "domain": domain, "display_order": order, "is_active": True,
        })
    order_in: dict[str, int] = {}
    for lib in LIBRARY.values():
        order_in[lib.category] = order_in.get(lib.category, 0) + 10
        spec = get_handler(lib.module_id)
        counts["sections"] += await sections.seed({
            "section_id": lib.module_id,
            "module_id": lib.category,
            "name": lib.name,
            "description": lib.description,
            "display_order": order_in[lib.category],
            "handler": lib.module_id,
            "featured": False,
            "config": {"settings": dict(spec.settings) if spec else {}, "unsupported_reason": None},
            "is_active": True,
            "listed": False,
            "library": True,
        })
    return counts


async def _migrate_0003() -> dict:
    """Retire the "Custom Modules" categories: every user-built module in one
    moves into the existing category it is most related to; a module related
    to none (e.g. a person's name typed as a module) is deactivated instead.
    The emptied custom categories are then deleted."""
    from app.reporting.library.placement import best_category, module_words  # noqa: PLC0415

    modules, sections = ModuleRepository(), SectionRepository()
    counts = {"moved": 0, "deactivated": 0, "categories_deleted": 0}
    all_categories = await modules.list()
    custom_ids = [c["_id"] for c in all_categories if c["_id"].startswith("custom_")]
    if not custom_ids:
        return counts
    for doc in await sections.list(module_ids=custom_ids):
        old = next(c for c in all_categories if c["_id"] == doc["module_id"])
        domain = old.get("domain")
        targets = [c for c in all_categories
                   if c.get("domain") == domain and c.get("is_active") and c["_id"] not in custom_ids]
        by_category: dict[str, list[dict]] = {}
        for s in await sections.list(module_ids=[c["_id"] for c in targets]):
            by_category.setdefault(s["module_id"], []).append(s)
        definition = (doc.get("config") or {}).get("definition") or {}
        words = module_words(doc.get("name") or "", definition.get("goal") or "",
                             definition.get("keywords") or [])
        target = best_category(words, targets, by_category)
        if target is None:
            fallback = targets[0]["_id"] if targets else doc["module_id"]
            await sections.update(doc["_id"], {"module_id": fallback, "is_active": False})
            counts["deactivated"] += 1
            _log.info("event=custom_module_deactivated section=%s reason=no_related_category", doc["_id"])
            continue
        order = max((s.get("display_order", 0) for s in by_category.get(target["_id"], [])), default=0) + 10
        await sections.update(doc["_id"], {"module_id": target["_id"], "display_order": order})
        counts["moved"] += 1
        _log.info("event=custom_module_moved section=%s category=%s", doc["_id"], target["_id"])
    for cid in custom_ids:
        if not await sections.count_for_module(cid):
            counts["categories_deleted"] += int(await modules.delete(cid))
    return counts


_MIGRATIONS = [
    (_MIGRATION_ID, _migrate_0001),
    ("0002_module_library", _migrate_0002),
    ("0003_custom_into_categories", _migrate_0003),
]
_done: set[int] = set()
_lock = asyncio.Lock()


async def run_reporting_migrations() -> list[str]:
    """Apply pending migrations; returns the ids applied by this call."""
    db = get_db()
    key = id(db.client)
    if key in _done:
        return []
    async with _lock:
        if key in _done:
            return []
        col = db[REPORTING_MIGRATIONS]
        applied: list[str] = []
        for migration_id, fn in _MIGRATIONS:
            if await col.find_one({"_id": migration_id}):
                continue
            counts = await fn()
            await col.update_one(
                {"_id": migration_id},
                {"$setOnInsert": {"applied_at": now_iso(), "counts": counts}},
                upsert=True,
            )
            applied.append(migration_id)
            _log.info("event=reporting_migration_applied id=%s counts=%s", migration_id, counts)
        _done.add(key)
        return applied


if __name__ == "__main__":  # pragma: no cover - manual entry point
    from app.reporting.repositories.indexes import ensure_reporting_indexes

    async def _main() -> None:
        await ensure_reporting_indexes()
        applied = await run_reporting_migrations()
        print("applied:", applied or "nothing (already up to date)")

    asyncio.run(_main())
