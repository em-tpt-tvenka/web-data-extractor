"""Report module/section catalog and per-report section configuration.

Everything here reads the database: ``report_modules`` / ``report_sections``
say which modules and sections exist; ``report_section_configs`` says which
sections each report contains. The only thing taken from code is whether a
section's ``handler`` is a registered analysis (catalog/handlers.py).
"""

from __future__ import annotations

from typing import Any

from app.core.exceptions import (
    ReportCatalogConflictError,
    ReportCatalogNotFoundError,
    ReportCatalogValidationError,
    ReportNotFoundError,
)
from app.core.logging import get_logger
from app.reporting.catalog.handlers import (
    DOMAINS,
    HANDLER_UNSUPPORTED,
    HANDLERS,
    domain_of_summary_type,
    get_handler,
    resolved_settings,
)
from app.reporting.catalog.migrations import run_reporting_migrations
import re

from app.reporting.guidance.retrieval_service import GuidanceRetrievalService
from app.reporting.library import CUSTOM_HANDLER_IDS, LIBRARY, run_module
from app.reporting.library.builder import (
    CUSTOM_HANDLERS,
    build_custom_module,
    build_definition,
    match_library,
    preview_payload,
    refine_module_idea,
    suggest_module_ideas,
    validate_definition,
)
from app.reporting.library.placement import (
    best_category,
    catalog_vocabulary,
    confidence_label,
    is_analysis_topic,
    module_words,
    related_modules,
    score_category,
    tokens,
)
from app.reporting.repositories.catalog_repository import (
    ModuleRepository,
    ReportSectionRepository,
    SectionRepository,
)
from app.reporting.repositories.indexes import ensure_reporting_indexes
from app.reporting.repositories.report_repository import ReportRepository
from app.reporting.schemas.report_catalog import (
    ModuleCreate,
    ModuleUpdate,
    ReportSectionsAdd,
    ReportSectionUpdate,
    SectionCreate,
    SectionUpdate,
)
from app.reporting.utils.report_helpers import now_iso
from app.storage.database import get_db

_log = get_logger("reporting.catalog")

_ORDER_STEP = 10

# Shown when a typed module / section is not a data-analysis topic.
INCORRECT_MODULE = "Incorrect module"
INCORRECT_SECTION = "Incorrect section"


async def ensure_catalog() -> None:
    """Indexes + pending catalog migrations (both cached after the first call)."""
    await ensure_reporting_indexes()
    await run_reporting_migrations()


def _module_out(doc: dict) -> dict:
    return {
        "module_id": doc["_id"],
        "name": doc.get("name"),
        "description": doc.get("description") or "",
        "domain": doc.get("domain"),
        "display_order": doc.get("display_order", 0),
        "is_active": bool(doc.get("is_active")),
        "created_at": doc.get("created_at"),
        "updated_at": doc.get("updated_at"),
    }


def _placement_out(category: dict | None) -> dict | None:
    """The report category (UI: "section") a new module goes into."""
    if category is None:
        return None
    return {"module_id": category["_id"], "name": category.get("name")}


def _section_out(doc: dict, module: dict | None = None) -> dict:
    spec = get_handler(doc.get("handler"))
    config = doc.get("config") or {}
    module_active = module is None or bool(module.get("is_active"))
    return {
        "section_id": doc["_id"],
        "module_id": doc.get("module_id"),
        "name": doc.get("name"),
        "description": doc.get("description") or "",
        "display_order": doc.get("display_order", 0),
        "handler": doc.get("handler"),
        "featured": bool(doc.get("featured")),
        "config": {
            "settings": config.get("settings") or {},
            "unsupported_reason": config.get("unsupported_reason"),
            # User-built modules: the generated analysis definition.
            "definition": config.get("definition"),
        },
        "is_active": bool(doc.get("is_active")),
        # Library modules stay unlisted (out of the wizard / pickers) until
        # added from the module catalog.
        "listed": bool(doc.get("listed", True)),
        "library": bool(doc.get("library")),
        "custom": bool(doc.get("custom")),
        "domain": spec.domain if spec else None,
        "has_narrative": spec.has_narrative if spec else False,
        # Can be put in a report: active, in an active module, with a
        # handler the engine can run.
        "available": bool(doc.get("is_active")) and module_active and spec is not None,
        "created_at": doc.get("created_at"),
        "updated_at": doc.get("updated_at"),
    }


class SectionCatalogService:
    def __init__(self) -> None:
        self.modules = ModuleRepository()
        self.sections = SectionRepository()
        self.report_sections = ReportSectionRepository()
        self.reports = ReportRepository()
        self.guidance = GuidanceRetrievalService()

    # ── catalog reads ─────────────────────────────────────────────────────

    async def catalog(self, *, domain: str | None = None, include_inactive: bool = False,
                      include_unlisted: bool = False) -> list[dict]:
        """Modules (catalog order) each with its sections (catalog order).
        Unlisted library sections -- and library categories with none
        listed yet -- are left out unless ``include_unlisted``."""
        await ensure_catalog()
        modules = await self.modules.list(active_only=not include_inactive, domain=domain)
        by_id = {m["_id"]: m for m in modules}
        sections = await self.sections.list(
            active_only=not include_inactive, module_ids=list(by_id))
        out: list[dict] = []
        for m in modules:
            all_secs = [_section_out(s, m) for s in sections if s.get("module_id") == m["_id"]]
            visible = all_secs if include_unlisted else [s for s in all_secs if s["listed"]]
            if all_secs and not visible:
                continue
            entry = _module_out(m)
            entry["sections"] = visible
            out.append(entry)
        return out

    async def ordered_sections(self, domain: str) -> list[dict]:
        """Every section a report of ``domain`` can contain, in catalog order."""
        return [s for m in await self.catalog(domain=domain)
                for s in m["sections"] if s["available"] and s["domain"] == domain]

    async def default_section_ids(self, domain: str) -> list[str]:
        """Sections a report gets when none were chosen: the domain's
        featured sections, or every available one if none is featured."""
        available = await self.ordered_sections(domain)
        featured = [s["section_id"] for s in available if s["featured"]]
        return featured or [s["section_id"] for s in available]

    async def unsupported_sections(self) -> dict[str, str]:
        """Catalog entries the data cannot back, with what each would need."""
        await ensure_catalog()
        out: dict[str, str] = {}
        for s in await self.sections.list():
            reason = (s.get("config") or {}).get("unsupported_reason")
            if reason:
                out[s["_id"]] = reason
        return out

    async def get_section(self, section_id: str) -> dict:
        await ensure_catalog()
        doc = await self.sections.get(section_id)
        if doc is None:
            raise ReportCatalogNotFoundError(f"section '{section_id}' not found")
        return _section_out(doc, await self.modules.get(doc.get("module_id")))

    async def module_sections(self, module_id: str, *, include_inactive: bool = False) -> dict:
        await ensure_catalog()
        module = await self.modules.get(module_id)
        if module is None:
            raise ReportCatalogNotFoundError(f"module '{module_id}' not found")
        sections = await self.sections.list(active_only=not include_inactive, module_ids=[module_id])
        out = _module_out(module)
        out["sections"] = [_section_out(s, module) for s in sections]
        return out

    # ── module library ────────────────────────────────────────────────────

    async def _field_coverage(self, sources: set[str]) -> dict[str, dict]:
        """For each ``collection.path``: how many scraped records carry it."""
        db = get_db()
        totals: dict[str, int] = {}
        out: dict[str, dict] = {}
        for source in sorted(sources):
            coll, path = source.split(".", 1)
            if coll not in totals:
                totals[coll] = await db[coll].count_documents({})
            have = await db[coll].count_documents({path: {"$nin": [None, "", []]}}) if totals[coll] else 0
            out[source] = {"records": totals[coll], "with_field": have,
                           "coverage_pct": round(100.0 * have / totals[coll], 1) if totals[coll] else 0.0}
        return out

    async def library(self, *, domain: str | None = None) -> list[dict]:
        """The module library: every library module grouped by category, with
        its full definition (fields, metrics, prompt, report template), whether
        it is already added (``listed``) and a data check of its required
        fields against the scraped collections."""
        await ensure_catalog()
        modules = {m["_id"]: m for m in await self.modules.list(domain=domain)}
        docs = [d for d in await self.sections.list(module_ids=list(modules)) if d.get("library")]
        coverage = await self._field_coverage(
            {f.source for d in docs if (lib := LIBRARY.get(d.get("handler"))) for f in lib.fields})
        out: dict[str, dict] = {}
        for d in docs:
            lib = LIBRARY.get(d.get("handler"))
            if lib is None:
                continue
            m = modules[d["module_id"]]
            checks = []
            for f in lib.fields:
                c = coverage[f.source]
                checks.append({"field": f.field, "label": f.label, "source": f.source,
                               "coverage_pct": c["coverage_pct"], "records": c["records"],
                               "min_coverage_pct": f.min_coverage_pct,
                               "ok": c["coverage_pct"] >= f.min_coverage_pct})
            entry = out.setdefault(m["_id"], {**_module_out(m), "sections": []})
            entry["sections"].append({
                **_section_out(d, m),
                "definition": lib.definition(),
                "data_check": {"ready": all(c["ok"] for c in checks), "fields": checks},
            })
        return [out[mid] for mid in modules if mid in out]

    async def add_library_module(self, section_id: str) -> dict:
        """Add a library module to the catalog (``listed: true``) so it can be
        chosen for reports; idempotent."""
        await ensure_catalog()
        doc = await self.sections.get(section_id)
        if doc is None or not doc.get("library"):
            raise ReportCatalogNotFoundError(f"library module '{section_id}' not found")
        if not doc.get("listed") or not doc.get("is_active"):
            doc = await self.sections.update(section_id, {"listed": True, "is_active": True})
            _log.info("event=library_module_added section=%s", section_id)
        return _section_out(doc, await self.modules.get(doc.get("module_id")))

    # ── user-built modules (+ Add module) ─────────────────────────────────

    async def _preview(self, module, domain: str) -> dict:
        """Run a module on the whole scraped dataset of its domain."""
        from app.reporting.schemas.report_request import SummaryFiltersIn  # noqa: PLC0415
        from app.reporting.services.price_data_service import PriceDataService  # noqa: PLC0415
        from app.reporting.services.report_data_service import ReportDataService  # noqa: PLC0415

        filters = SummaryFiltersIn()
        records = ((await PriceDataService().fetch(filters)).listings if domain == "pricing"
                   else (await ReportDataService().fetch(filters)).reviews)
        return preview_payload(run_module(module, records, {}))

    async def _placement_context(self, domain: str) -> tuple[list[dict], dict[str, list[dict]], set[str]]:
        """Active report categories of ``domain`` (UI: "sections", in display
        order), the modules in each, and the topic words the catalog already
        uses. User-built modules are left out of the vocabulary so a bad
        name saved earlier can't vouch for itself."""
        categories = await self.modules.list(active_only=True, domain=domain)
        docs = await self.sections.list(module_ids=[c["_id"] for c in categories])
        by_category: dict[str, list[dict]] = {}
        for doc in docs:
            by_category.setdefault(doc["module_id"], []).append(doc)
        vocab = catalog_vocabulary(categories, [d for d in docs if not d.get("custom")])
        for spec in await self.guidance.approved_specs_for_domain(domain):
            for section in spec.get("sections") or ():
                vocab.update(tokens(section.get("name") or ""))
            for kpi in spec.get("kpi_definitions") or ():
                vocab.update(tokens(kpi.get("name") or ""))
        return categories, by_category, vocab

    async def _guidance_references(self, domain: str, words: set[str]) -> list[str]:
        """Approved guidance section names this module's words overlap with --
        a hint that the module may satisfy (or duplicate) a guided report
        section, surfaced to the user, never auto-applied."""
        out = []
        for spec in await self.guidance.approved_specs_for_domain(domain):
            for section in spec.get("sections") or ():
                name = section.get("name") or ""
                if set(tokens(name)) & words:
                    out.append(name)
        return out

    async def _sample_texts(
        self, domain: str, *, tenant_id: str | None, project_id: str | None, limit: int = 40,
    ) -> list[str]:
        """A spread-out sample of the real scraped text this domain's
        modules are built from (review text, or product listing titles for
        pricing), scoped the same way a report would be. Used only to ground
        ``suggest_modules``'s LLM prompt in what the data actually says --
        never previewed or saved."""
        from app.reporting.schemas.report_request import SummaryFiltersIn  # noqa: PLC0415
        from app.reporting.services.price_data_service import PriceDataService  # noqa: PLC0415
        from app.reporting.services.report_data_service import ReportDataService  # noqa: PLC0415

        filters = SummaryFiltersIn(tenant_id=tenant_id, project_id=project_id)
        if domain == "pricing":
            texts = [listing.get("product_name") or ""
                     for listing in (await PriceDataService().fetch(filters)).listings]
        else:
            texts = [review.get("text") or ""
                     for review in (await ReportDataService().fetch(filters)).reviews]
        texts = [t.strip() for t in texts if t.strip()]
        if len(texts) <= limit:
            return texts
        step = len(texts) / limit
        return [texts[int(i * step)] for i in range(limit)]

    async def suggest_modules(
        self, domain: str, *, tenant_id: str | None = None, project_id: str | None = None, limit: int = 5,
    ) -> list[dict]:
        """New "+ Add module" ideas: the configured LLM looks at a sample of
        the actual scraped data plus the catalog's existing module/section
        names, and proposes name + goal pairs for themes not already
        covered -- a one-click starting point, not a saved module. Each
        suggestion still goes through the normal build/preview/create
        validation once picked. Empty list (not an error) when no LLM is
        configured or there is no data to ground it in."""
        await ensure_catalog()
        if domain not in DOMAINS:
            raise ReportCatalogValidationError(f"domain must be one of {DOMAINS}")
        categories, by_category, _ = await self._placement_context(domain)
        existing_names = [c["name"] for c in categories] + [
            s["name"] for sections in by_category.values() for s in sections]
        sample = await self._sample_texts(domain, tenant_id=tenant_id, project_id=project_id)
        return await suggest_module_ideas(existing_names, sample, domain, limit)

    async def suggest_module_variants(
        self, name: str, goal: str, domain: str, *,
        tenant_id: str | None = None, project_id: str | None = None, limit: int = 4,
    ) -> list[dict]:
        """Improvised variants of a module the user is already typing (its
        ``name``/``goal``): sharper or more specific phrasings of the SAME
        idea, verified against a real sample of the scraped data and the
        catalog's existing names. Empty list (not an error) when there is
        nothing typed yet, no LLM is configured, or there is no data to
        ground it in."""
        await ensure_catalog()
        if domain not in DOMAINS:
            raise ReportCatalogValidationError(f"domain must be one of {DOMAINS}")
        categories, by_category, _ = await self._placement_context(domain)
        existing_names = [c["name"] for c in categories] + [
            s["name"] for sections in by_category.values() for s in sections]
        sample = await self._sample_texts(domain, tenant_id=tenant_id, project_id=project_id)
        return await refine_module_idea(name, goal, existing_names, sample, domain, limit)

    async def build_module(self, name: str, goal: str, domain: str) -> dict:
        """Turn a typed module name + goal into a module definition and run it
        on the scraped data as a preview. Nothing is saved.

        Rejected with "Incorrect module" when the text is not a data-analysis
        topic. ``placement`` names the existing category (UI: "section") the
        module will be added to, or is None when it is not related to any:
        the user then adds a new section for it."""
        await ensure_catalog()
        name, goal = (name or "").strip(), (goal or "").strip()
        if domain not in DOMAINS:
            raise ReportCatalogValidationError(f"domain must be one of {DOMAINS}")
        if len(name) < 3:
            raise ReportCatalogValidationError("give the module a name of at least 3 characters")
        categories, by_category, vocab = await self._placement_context(domain)
        if not await is_analysis_topic(f"{name} {goal}", domain, kind="module", extra_vocab=vocab):
            raise ReportCatalogValidationError(INCORRECT_MODULE)

        library_id = match_library(name, goal, domain)
        if library_id:
            lib = LIBRARY[library_id]
            doc = await self.sections.get(library_id)
            category = next((c for c in categories if doc and c["_id"] == doc.get("module_id")), None)
            words = module_words(name, goal, lib.definition().get("keywords") or [])
            return {"kind": "library", "section_id": library_id, "name": lib.name,
                    "definition": lib.definition(), "preview": await self._preview(lib, domain),
                    "placement": _placement_out(category), "confidence": "high",
                    "related_modules": [], "guidance_references": await self._guidance_references(domain, words)}
        try:
            definition = validate_definition(await build_definition(name, goal, domain))
        except ValueError as exc:
            raise ReportCatalogValidationError(str(exc)) from exc
        module = build_custom_module("preview", definition)
        words = module_words(name, goal, definition.get("keywords") or [])
        category = best_category(words, categories, by_category)
        siblings = by_category.get(category["_id"], []) if category else []
        score = score_category(words, category, siblings) if category else 0
        return {"kind": "custom", "name": name, "definition": definition,
                "preview": await self._preview(module, domain),
                "placement": _placement_out(category), "confidence": confidence_label(score),
                "related_modules": related_modules(words, siblings),
                "guidance_references": await self._guidance_references(domain, words)}

    async def _create_category(self, new_section: dict, domain: str) -> dict:
        """A new report category (UI: "section") for a module that fits no
        existing one. Validated like a module: it must be a data-analysis
        topic. Created only together with its first module (see
        ``create_custom_module``), so a section never exists empty."""
        name = (new_section.get("name") or "").strip()
        description = (new_section.get("description") or "").strip()
        if len(name) < 3:
            raise ReportCatalogValidationError("give the section a name of at least 3 characters")
        categories, _, vocab = await self._placement_context(domain)
        if not await is_analysis_topic(f"{name} {description}", domain, kind="section", extra_vocab=vocab):
            raise ReportCatalogValidationError(INCORRECT_SECTION)
        everything = await self.modules.list()
        if any((c.get("name") or "").strip().lower() == name.lower() for c in everything):
            raise ReportCatalogConflictError(f"a section named '{name}' already exists")
        slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:48] or "section"
        if not slug[0].isalpha():
            slug = f"s_{slug}"
        order = max((c.get("display_order", 0) for c in everything), default=0) + _ORDER_STEP
        for i in range(1, 100):
            module_id = f"user_{slug}" if i == 1 else f"user_{slug}_{i}"
            if await self.modules.create({
                "module_id": module_id, "name": name,
                "description": description or f"{name} analyses.",
                "domain": domain, "display_order": order, "is_active": True, "user_created": True,
            }):
                break
        else:
            raise ReportCatalogConflictError(f"no free id for section '{name}'")
        _log.info("event=user_section_created module=%s domain=%s", module_id, domain)
        return await self.modules.get(module_id)

    async def create_custom_module(
        self, name: str, goal: str, domain: str, new_section: dict | None = None,
    ) -> dict:
        """Build (again, server-side), validate against the data and save a
        typed module so it can be used in reports.

        It goes into the existing category it is most related to. When it is
        related to none, ``new_section`` ({name, description}) must be given:
        that section is created with this module as its first one (409 with
        "add a new section" when it is missing). A goal naming a built-in
        library analysis adds that module; a name already used in the target
        category returns that module."""
        built = await self.build_module(name, goal, domain)
        if built["preview"]["status"] != "ok":
            raise ReportCatalogValidationError(
                f"cannot add '{built['name']}': {built['preview']['reason']}")
        if built["kind"] == "library":
            return {**await self.add_library_module(built["section_id"]), "kind": "library",
                    "placement": built["placement"], "confidence": built["confidence"],
                    "related_modules": built["related_modules"],
                    "guidance_references": built["guidance_references"]}

        created_category = False
        if built["placement"] is not None:
            category = await self.modules.get(built["placement"]["module_id"])
        elif new_section:
            category = await self._create_category(new_section, domain)
            created_category = True
        else:
            raise ReportCatalogConflictError(
                f"'{built['name']}' is not related to any existing section: add a new section for it")
        cat_id = category["_id"]
        siblings = await self.sections.list(module_ids=[cat_id])
        for doc in siblings:
            if (doc.get("name") or "").strip().lower() == built["name"].lower():
                if not doc.get("is_active"):
                    doc = await self.sections.update(doc["_id"], {"is_active": True})
                return {**_section_out(doc, category), "kind": "existing",
                        "confidence": built["confidence"], "related_modules": built["related_modules"],
                        "guidance_references": built["guidance_references"]}

        definition = built["definition"]
        slug = re.sub(r"[^a-z0-9]+", "_", built["name"].lower()).strip("_")[:48] or "module"
        if not slug[0].isalpha():
            slug = f"m_{slug}"
        order = max((d.get("display_order", 0) for d in siblings), default=0) + _ORDER_STEP
        handler = CUSTOM_HANDLERS[domain]
        for i in range(1, 100):
            section_id = f"custom_{slug}" if i == 1 else f"custom_{slug}_{i}"
            created = await self.sections.create({
                "section_id": section_id, "module_id": cat_id, "name": built["name"],
                "description": goal.strip() or f"Custom analysis of {built['name']}.",
                "display_order": order, "handler": handler, "featured": False,
                "config": {"settings": dict(HANDLERS[handler].settings), "unsupported_reason": None,
                           "definition": definition},
                "is_active": True, "listed": True, "custom": True,
            })
            if created:
                break
        else:
            if created_category:
                await self.modules.delete(cat_id)  # never leave a section without a module
            raise ReportCatalogConflictError(f"no free id for module '{built['name']}'")
        _log.info("event=custom_module_created section=%s category=%s keywords=%d group_by=%s source=%s",
                  section_id, cat_id, len(definition["keywords"]), definition["group_by"],
                  definition.get("source"))
        return {**_section_out(await self.sections.get(section_id), category), "kind": "custom",
                "placement": _placement_out(category), "new_section": created_category,
                "confidence": built["confidence"], "related_modules": built["related_modules"],
                "guidance_references": built["guidance_references"]}

    # ── validation ────────────────────────────────────────────────────────

    async def _validated(self, section_ids: list[str], domain: str) -> list[dict]:
        """Catalog docs for ``section_ids`` (duplicates dropped, order kept),
        or a 404/422 naming every id that cannot be used in a ``domain`` report."""
        await ensure_catalog()
        unique = list(dict.fromkeys(section_ids))
        docs = {d["_id"]: d for d in await self.sections.list(section_ids=unique)}
        modules = {m["_id"]: m for m in await self.modules.list()}
        missing = [sid for sid in unique if sid not in docs]
        if missing:
            raise ReportCatalogNotFoundError(f"unknown section(s): {', '.join(missing)}")
        problems: list[str] = []
        for sid in unique:
            out = _section_out(docs[sid], modules.get(docs[sid].get("module_id")))
            if not out["available"]:
                problems.append(f"{sid} (inactive or not runnable)")
            elif not out["listed"]:
                problems.append(f"{sid} (a module-library module: add it from the module catalog first)")
            elif out["domain"] != domain:
                problems.append(f"{sid} (a {out['domain']} section, this is a {domain} report)")
        if problems:
            raise ReportCatalogValidationError("cannot use section(s): " + "; ".join(problems))
        return [docs[sid] for sid in unique]

    async def sections_for_new_report(self, summary_type: str, requested: list[str] | None) -> list[dict]:
        """Validated sections for a report being created, in catalog order."""
        domain = domain_of_summary_type(summary_type)
        ids = requested or await self.default_section_ids(domain)
        if not ids:
            raise ReportCatalogValidationError(
                f"no active {domain} sections are configured in the report catalog")
        chosen = {d["_id"] for d in await self._validated(ids, domain)}
        ordered = await self.ordered_sections(domain)
        return [s for s in ordered if s["section_id"] in chosen]

    async def attach_new_report(self, report_id: str, sections: list[dict],
                                settings: dict[str, dict] | None = None) -> None:
        for i, s in enumerate(sections, start=1):
            await self.report_sections.add(
                report_id, {"_id": s["section_id"], "module_id": s["module_id"]},
                i * _ORDER_STEP, (settings or {}).get(s["section_id"]))

    # ── per-report sections ───────────────────────────────────────────────

    async def _report(self, report_id: str) -> tuple[dict, str]:
        doc = await self.reports.get(report_id)
        if doc is None:
            raise ReportNotFoundError(f"report '{report_id}' not found")
        summary_type = (doc.get("request") or {}).get("summary_type") or doc.get("report_type") or ""
        return doc, domain_of_summary_type(summary_type)

    async def _ensure_removable(self, report: dict, section_id: str) -> None:
        """A section backing a required guidance handler can never be removed
        from a report its approved spec applies to. No-op when the feature is
        disabled or no approved spec applies to this report's scope."""
        section = await self.sections.get(section_id)
        if section is None or not section.get("handler"):
            return
        spec = await self.guidance.resolve_spec(
            report.get("report_type"), report.get("tenant_id"), report.get("project_id"))
        if section["handler"] in self.guidance.mandatory_handler_ids(spec):
            raise ReportCatalogValidationError(
                f"section '{section_id}' is required by the approved report template "
                "and cannot be removed")

    async def _sync_report(self, report_id: str, *, changed: bool) -> list[str]:
        """Mirror the configured section ids onto the report document's
        ``include_sections`` (kept for existing API consumers)."""
        ids = await self.report_sections.section_ids(report_id)
        fields: dict[str, Any] = {"include_sections": ids}
        if changed:
            fields["sections_updated_at"] = now_iso()
        await self.reports.update(report_id, **fields)
        return ids

    async def report_configuration(self, report_id: str) -> dict:
        """The report's sections (with catalog metadata and effective
        settings), the sections it could still add, and the modules."""
        await ensure_catalog()
        report, domain = await self._report(report_id)
        rows = await self.report_sections.for_report(report_id)
        docs = {d["_id"]: d for d in await self.sections.list(section_ids=[r["section_id"] for r in rows])}
        modules = await self.catalog(domain=domain)
        module_by_id = {m["module_id"]: m for m in modules}
        configured = []
        for r in rows:
            doc = docs.get(r["section_id"])
            if doc is None:
                # Removed from the catalog after it was added: shown so it can be removed.
                configured.append({"section_id": r["section_id"], "module_id": r.get("module_id"),
                                   "name": r["section_id"], "description": "", "available": False,
                                   "display_order": r.get("display_order"), "settings": r.get("settings") or {},
                                   "effective_settings": {}, "missing_from_catalog": True})
                continue
            out = _section_out(doc, await self.modules.get(doc.get("module_id")))
            out.update({
                "display_order": r.get("display_order"),
                "catalog_display_order": doc.get("display_order", 0),
                "settings": r.get("settings") or {},
                "effective_settings": resolved_settings(
                    doc.get("handler"), (doc.get("config") or {}).get("settings"), r.get("settings")),
                "module_name": (module_by_id.get(doc.get("module_id")) or {}).get("name"),
                "added_at": r.get("created_at"),
            })
            configured.append(out)
        have = {r["section_id"] for r in rows}
        available = [
            {**s, "module_name": m["name"]}
            for m in modules for s in m["sections"]
            if s["available"] and s["domain"] == domain and s["section_id"] not in have
        ]
        return {
            "report_id": report_id,
            "domain": domain,
            "sections": configured,
            "available_sections": available,
            "modules": modules,
            "sections_updated_at": report.get("sections_updated_at"),
            "completed_at": report.get("completed_at"),
            "needs_regeneration": bool(report.get("sections_updated_at") and report.get("completed_at")
                                       and report["sections_updated_at"] > report["completed_at"]),
        }

    async def add_to_report(self, report_id: str, body: ReportSectionsAdd) -> dict:
        _, domain = await self._report(report_id)
        docs = await self._validated(body.section_ids, domain)
        rows = await self.report_sections.for_report(report_id)
        next_order = max((r.get("display_order") or 0 for r in rows), default=0) + _ORDER_STEP
        added, duplicates = [], []
        for doc in docs:
            if await self.report_sections.add(report_id, doc, next_order, body.settings.get(doc["_id"])):
                added.append(doc["_id"])
                next_order += _ORDER_STEP
            else:
                duplicates.append(doc["_id"])
        await self._sync_report(report_id, changed=bool(added))
        _log.info("event=report_sections_added report_id=%s added=%s duplicates=%s",
                  report_id, added, duplicates)
        result = await self.report_configuration(report_id)
        result.update(added=added, skipped_duplicates=duplicates)
        return result

    async def remove_from_report(self, report_id: str, section_id: str) -> dict:
        report, _domain = await self._report(report_id)
        ids = await self.report_sections.section_ids(report_id)
        if section_id not in ids:
            raise ReportCatalogNotFoundError(f"section '{section_id}' is not in report '{report_id}'")
        if len(ids) == 1:
            raise ReportCatalogValidationError("a report needs at least one section; add another first")
        await self._ensure_removable(report, section_id)
        await self.report_sections.remove(report_id, section_id)
        await self._sync_report(report_id, changed=True)
        _log.info("event=report_section_removed report_id=%s section=%s", report_id, section_id)
        return await self.report_configuration(report_id)

    async def update_report_section(self, report_id: str, section_id: str,
                                    body: ReportSectionUpdate) -> dict:
        await self._report(report_id)
        if section_id not in await self.report_sections.section_ids(report_id):
            raise ReportCatalogNotFoundError(f"section '{section_id}' is not in report '{report_id}'")
        fields = body.model_dump(exclude_none=True)
        await self.report_sections.update(report_id, section_id, fields)
        await self._sync_report(report_id, changed=bool(fields))
        return await self.report_configuration(report_id)

    async def reorder_report_sections(self, report_id: str, section_ids: list[str]) -> dict:
        await self._report(report_id)
        current = await self.report_sections.section_ids(report_id)
        if sorted(current) != sorted(dict.fromkeys(section_ids)) or len(section_ids) != len(current):
            raise ReportCatalogValidationError(
                "section_ids must list exactly the report's current sections")
        for i, sid in enumerate(section_ids, start=1):
            await self.report_sections.update(report_id, sid, {"display_order": i * _ORDER_STEP})
        await self._sync_report(report_id, changed=True)
        return await self.report_configuration(report_id)

    async def sections_for_run(self, report_id: str, summary_type: str) -> list[dict]:
        """What a report generation renders: the report's configured sections
        in order, each with name/description/handler/effective settings from
        the database. Sections since removed from the catalog, deactivated or
        of the other domain are skipped (logged), never guessed."""
        await ensure_catalog()
        domain = domain_of_summary_type(summary_type)
        rows = await self.report_sections.for_report(report_id)
        if not rows:
            # A report stored without configuration (created through the API
            # before its sections were attached): give it the defaults.
            await self.attach_new_report(report_id, await self.sections_for_new_report(summary_type, None))
            await self._sync_report(report_id, changed=False)
            rows = await self.report_sections.for_report(report_id)
        docs = {d["_id"]: d for d in await self.sections.list(section_ids=[r["section_id"] for r in rows])}
        modules = {m["_id"]: m for m in await self.modules.list()}
        out: list[dict] = []
        for r in rows:
            doc = docs.get(r["section_id"])
            meta = _section_out(doc, modules.get(doc.get("module_id"))) if doc else None
            if meta is None or not meta["available"] or meta["domain"] != domain:
                _log.warning("event=report_section_skipped report_id=%s section=%s reason=%s",
                             report_id, r["section_id"],
                             "not in catalog" if meta is None else "inactive / not runnable / other domain")
                continue
            out.append({
                "section_id": meta["section_id"],
                "name": meta["name"],
                "description": meta["description"],
                "handler": meta["handler"],
                "definition": meta["config"].get("definition"),
                "settings": resolved_settings(
                    meta["handler"], meta["config"]["settings"], r.get("settings")),
            })
        return out

    # ── catalog management ────────────────────────────────────────────────

    async def create_module(self, body: ModuleCreate) -> dict:
        await ensure_catalog()
        if body.domain not in DOMAINS:
            raise ReportCatalogValidationError(f"domain must be one of {list(DOMAINS)}")
        if not await self.modules.create(body.model_dump()):
            raise ReportCatalogConflictError(f"module '{body.module_id}' already exists")
        return _module_out(await self.modules.get(body.module_id))

    async def update_module(self, module_id: str, body: ModuleUpdate) -> dict:
        await ensure_catalog()
        if await self.modules.get(module_id) is None:
            raise ReportCatalogNotFoundError(f"module '{module_id}' not found")
        return _module_out(await self.modules.update(module_id, body.model_dump(exclude_none=True)))

    async def delete_module(self, module_id: str) -> dict:
        await ensure_catalog()
        if await self.modules.get(module_id) is None:
            raise ReportCatalogNotFoundError(f"module '{module_id}' not found")
        n_sections = await self.sections.count_for_module(module_id)
        if n_sections:
            raise ReportCatalogConflictError(
                f"module '{module_id}' still has {n_sections} section(s); move or delete them, "
                "or deactivate the module instead")
        await self.modules.delete(module_id)
        return {"deleted": module_id}

    def _check_handler(self, handler: str, module: dict) -> None:
        if handler == HANDLER_UNSUPPORTED:
            return
        if handler in CUSTOM_HANDLER_IDS:
            raise ReportCatalogValidationError(
                f"'{handler}' modules are built from an analysis goal: use POST /reports/library/create")
        spec = get_handler(handler)
        if spec is None:
            raise ReportCatalogValidationError(
                f"unknown handler '{handler}'; registered: {sorted(HANDLERS)}")
        if spec.domain != module.get("domain"):
            raise ReportCatalogValidationError(
                f"handler '{handler}' reads {spec.domain} data but module "
                f"'{module['_id']}' is a {module.get('domain')} module")

    async def create_section(self, body: SectionCreate) -> dict:
        await ensure_catalog()
        module = await self.modules.get(body.module_id)
        if module is None:
            raise ReportCatalogNotFoundError(f"module '{body.module_id}' not found")
        self._check_handler(body.handler, module)
        doc = body.model_dump()
        if body.handler == HANDLER_UNSUPPORTED:
            doc["is_active"] = False
        if not await self.sections.create(doc):
            raise ReportCatalogConflictError(f"section '{body.section_id}' already exists")
        return _section_out(await self.sections.get(body.section_id), module)

    async def update_section(self, section_id: str, body: SectionUpdate) -> dict:
        await ensure_catalog()
        current = await self.sections.get(section_id)
        if current is None:
            raise ReportCatalogNotFoundError(f"section '{section_id}' not found")
        fields = body.model_dump(exclude_none=True)
        module_id = fields.get("module_id", current.get("module_id"))
        module = await self.modules.get(module_id)
        if module is None:
            raise ReportCatalogNotFoundError(f"module '{module_id}' not found")
        handler = fields.get("handler", current.get("handler"))
        self._check_handler(handler, module)
        if handler == HANDLER_UNSUPPORTED and fields.get("is_active"):
            raise ReportCatalogValidationError("an 'unsupported' section cannot be activated")
        updated = await self.sections.update(section_id, fields)
        if "module_id" in fields:
            # Keep the denormalised module id on report rows in step.
            from app.reporting.repositories import REPORT_SECTION_CONFIGS  # noqa: PLC0415
            from app.storage.database import get_db  # noqa: PLC0415
            await get_db()[REPORT_SECTION_CONFIGS].update_many(
                {"section_id": section_id}, {"$set": {"module_id": module_id}})
        return _section_out(updated, module)

    async def delete_section(self, section_id: str) -> dict:
        await ensure_catalog()
        if await self.sections.get(section_id) is None:
            raise ReportCatalogNotFoundError(f"section '{section_id}' not found")
        used = await self.report_sections.count_for_section(section_id)
        if used:
            raise ReportCatalogConflictError(
                f"section '{section_id}' is used by {used} report(s); deactivate it instead "
                "(is_active=false) so those reports keep their configuration")
        await self.sections.delete(section_id)
        return {"deleted": section_id}
