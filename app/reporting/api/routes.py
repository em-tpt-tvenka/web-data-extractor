"""Reporting API.

NOTE on isolation: this service has no authentication layer, so tenant/project
are optional scoping filters supplied by the caller rather than an authenticated
identity. Where a ``tenant_id``/``project_id`` query param is given on a read, it
must match the stored report or the resource is treated as not found — the hook a
real auth layer would enforce. Local artifact paths are never returned to the
caller; files are streamed through the download endpoints only.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Body, Query, status
from fastapi.responses import FileResponse

from app.core.config import settings
from app.core.exceptions import (
    ArtifactNotFoundError,
    ReportNotFoundError,
    SummaryNotFoundError,
)
from app.reporting.catalog.handlers import HANDLERS, domain_of_summary_type
from app.reporting.library import ModuleResult
from app.reporting.constants import (
    OutputFormat,
    ReportType,
    SummaryType,
)
from app.reporting.repositories.artifact_repository import ArtifactRepository
from app.reporting.repositories.insight_repository import InsightRepository
from app.reporting.repositories.report_repository import ReportRepository
from app.reporting.repositories.summary_repository import SummaryRepository
from app.reporting.schemas.report_catalog import (
    CustomModuleRequest,
    ModuleCreate,
    ModuleUpdate,
    ReportSectionsAdd,
    ReportSectionsReorder,
    ReportSectionUpdate,
    SectionCreate,
    SectionUpdate,
)
from app.reporting.schemas.report_request import ReportRequest, SummaryFiltersIn, SummaryRequest
from app.reporting.schemas.report_response import (
    ReportListResponse,
    ReportResponse,
    SummaryCreatedResponse,
)
from app.reporting.services.report_service import ReportService
from app.reporting.services.report_summary_service import ReportSummaryService
from app.reporting.services.section_catalog_service import SectionCatalogService
from app.storage.database import get_db

router = APIRouter(prefix="/reports", tags=["reports"])

_reports = ReportRepository()
_summaries = SummaryRepository()
_insights = InsightRepository()
_artifacts = ArtifactRepository()
_report_service = ReportService()
_summary_service = ReportSummaryService()
_catalog = SectionCatalogService()


def _to_response(doc: dict) -> ReportResponse:
    return ReportResponse(
        report_id=doc["_id"],
        tenant_id=doc.get("tenant_id"),
        project_id=doc.get("project_id"),
        report_type=doc.get("report_type"),
        status=doc.get("status"),
        summary_id=doc.get("summary_id"),
        include_sections=doc.get("include_sections", []),
        plan=doc.get("plan", {}),
        output_formats=doc.get("output_formats", []),
        llm=doc.get("llm", {}),
        artifacts={k: f"/api/v1/reports/{doc['_id']}/download/{ 'excel' if k=='xlsx' else k }"
                   for k in (doc.get("artifacts") or {})},
        insight_count=doc.get("insight_count", 0),
        unsupported_sections=doc.get("unsupported_sections", {}),
        error=doc.get("error"),
        created_at=doc.get("created_at"),
        completed_at=doc.get("completed_at"),
        sections_updated_at=doc.get("sections_updated_at"),
    )


def _check_scope(doc: dict, tenant_id: str | None, project_id: str | None) -> None:
    if tenant_id is not None and doc.get("tenant_id") not in (None, tenant_id):
        raise ReportNotFoundError("report not found in this tenant scope")
    if project_id is not None and doc.get("project_id") not in (None, project_id):
        raise ReportNotFoundError("report not found in this project scope")


async def _load_report(report_id: str, tenant_id=None, project_id=None) -> dict:
    doc = await _reports.get(report_id)
    if doc is None:
        raise ReportNotFoundError(f"report '{report_id}' not found")
    _check_scope(doc, tenant_id, project_id)
    return doc


# ── summaries ──────────────────────────────────────────────────────────────

@router.post("/summaries", response_model=SummaryCreatedResponse,
             status_code=status.HTTP_201_CREATED)
async def create_summary(request: SummaryRequest) -> SummaryCreatedResponse:
    filters = SummaryFiltersIn(
        tenant_id=request.tenant_id, project_id=request.project_id,
        platforms=request.platforms, brands=request.brands,
        categories=request.categories, products=request.products,
        sellers=request.sellers, date_range=request.date_range,
    )
    summary, reused = await _summary_service.get_or_create(filters, request.summary_type.value)
    return SummaryCreatedResponse(
        summary_id=summary.id, summary_type=summary.summary_type, reused=reused,
        data_coverage=summary.data_coverage.model_dump(), created_at=summary.created_at,
    )


@router.get("/summaries/{summary_id}")
async def get_summary(summary_id: str) -> dict:
    doc = await _summaries.get(summary_id)
    if doc is None:
        raise SummaryNotFoundError(f"summary '{summary_id}' not found")
    return doc


# ── config schema (declared BEFORE /{report_id} so it is not shadowed) ──────

@router.get("/config-schema")
async def report_config_schema(
    report_type: Annotated[str | None, Query(description="Only modules/sections usable by this report type")] = None,
) -> dict:
    """Everything the report wizard renders. ``modules`` (each with its
    ``sections``) comes from the report_modules / report_sections
    collections; ``sections`` is the flat list of usable section ids, kept
    for existing clients."""
    domain = domain_of_summary_type(report_type) if report_type else None
    modules = await _catalog.catalog(domain=domain)
    return {
        "summary_types": [t.value for t in SummaryType],
        "report_types": [t.value for t in ReportType],
        # Which catalog domain each report type draws its sections from.
        "report_type_domains": {t.value: domain_of_summary_type(t.value) for t in ReportType},
        "modules": modules,
        "sections": [s["section_id"] for m in modules for s in m["sections"] if s["available"]],
        "output_formats": [f.value for f in OutputFormat],
        "llm_providers": ["fallback", "ollama", "gemini", "openrouter"],
        "unsupported_sections": await _catalog.unsupported_sections(),
        "notes": "tenant_id/project_id are optional scoping filters (no auth layer).",
    }


# ── module library (declared before /{report_id}) ───────────────────────────

@router.get("/library")
async def module_library(
    report_type: Annotated[str | None, Query(description="Only modules usable by this report type")] = None,
    domain: Annotated[str | None, Query(description="Or: only modules of this domain (review | pricing)")] = None,
) -> dict:
    """The module library behind ``+ Add module``: real analytics modules
    grouped by category, each with its data fields, metrics, analysis prompt,
    report template, whether it is already added, and a data check of its
    fields against the scraped collections."""
    if report_type:
        domain = domain_of_summary_type(report_type)
    categories = await _catalog.library(domain=domain)
    return {"categories": categories,
            "count": sum(len(c["sections"]) for c in categories),
            "result_schema": ModuleResult.model_json_schema()}


@router.get("/library/suggestions")
async def suggest_modules(
    report_type: Annotated[str | None, Query(description="Only modules usable by this report type")] = None,
    domain: Annotated[str | None, Query(description="Or: only modules of this domain (review | pricing)")] = None,
    tenant_id: Annotated[str | None, Query()] = None,
    project_id: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=10)] = 5,
) -> dict:
    """New "+ Add module" ideas: the configured LLM looks at a sample of the
    actual scraped data (scoped by tenant_id/project_id when given) plus the
    catalog's existing module/section names, and proposes name + goal pairs
    for themes not already covered -- a one-click starting point for the
    typed-name form, not a saved module. Empty list (not an error) when no
    LLM is configured."""
    if report_type:
        domain = domain_of_summary_type(report_type)
    suggestions = await _catalog.suggest_modules(
        domain or "review", tenant_id=tenant_id, project_id=project_id, limit=limit)
    return {"suggestions": suggestions}


def _custom_domain(body: CustomModuleRequest) -> str:
    return domain_of_summary_type(body.report_type) if body.report_type else (body.domain or "review")


@router.post("/library/build")
async def build_custom_module(body: CustomModuleRequest) -> dict:
    """Preview a module built from a typed name + analysis goal: its
    generated definition (keywords, metrics, data fields, instructions,
    report layout) and its result on the scraped data. Saves nothing."""
    return await _catalog.build_module(body.name, body.goal, _custom_domain(body))


@router.post("/library/suggestions/refine")
async def refine_module_name(body: CustomModuleRequest) -> dict:
    """Improvised variants of the module the user is already typing (its
    ``name``/``goal`` in ``body``): sharper or more specific name + goal
    phrasings of the SAME idea, verified against a real sample of the
    scraped data and the catalog's existing names -- not a fresh, unrelated
    idea (see ``/library/suggestions``). A one-click refinement for the
    typed-name form, not a saved module. Empty list (not an error) when
    there is nothing typed yet or no LLM is configured."""
    variants = await _catalog.suggest_module_variants(body.name, body.goal, _custom_domain(body))
    return {"variants": variants}


@router.post("/library/create", status_code=status.HTTP_201_CREATED)
async def create_custom_module(body: CustomModuleRequest) -> dict:
    """Build, validate against the data and save a typed module so it can be
    used in reports, in the existing section it is most related to (422
    "Incorrect module" / "Incorrect section" for text that is not a
    data-analysis topic, 422 when the data cannot support it, 409 when it
    fits no section and no ``new_section`` was given)."""
    return await _catalog.create_custom_module(
        body.name, body.goal, _custom_domain(body),
        new_section=body.new_section.model_dump() if body.new_section else None,
    )


@router.post("/library/{section_id}/add")
async def add_library_module(section_id: str) -> dict:
    """Add a library module to the catalog so it can be used in reports."""
    return await _catalog.add_library_module(section_id)


# ── report module / section catalog (database-backed) ───────────────────────

@router.get("/handlers")
async def list_handlers() -> dict:
    """Analysis handlers a section record can point at."""
    return {"handlers": [
        {"handler": h.handler_id, "domain": h.domain, "has_narrative": h.has_narrative,
         "library": h.library,
         "settings": h.settings}
        for h in HANDLERS.values()
    ]}


@router.get("/modules")
async def list_modules(
    domain: Annotated[str | None, Query()] = None,
    include_inactive: Annotated[bool, Query()] = False,
) -> dict:
    modules = await _catalog.catalog(domain=domain, include_inactive=include_inactive)
    return {"modules": modules, "count": len(modules)}


@router.post("/modules", status_code=status.HTTP_201_CREATED)
async def create_module(body: ModuleCreate) -> dict:
    return await _catalog.create_module(body)


@router.get("/modules/{module_id}/sections")
async def get_module_sections(
    module_id: str, include_inactive: Annotated[bool, Query()] = False,
) -> dict:
    return await _catalog.module_sections(module_id, include_inactive=include_inactive)


@router.patch("/modules/{module_id}")
async def update_module(module_id: str, body: ModuleUpdate) -> dict:
    return await _catalog.update_module(module_id, body)


@router.delete("/modules/{module_id}")
async def delete_module(module_id: str) -> dict:
    return await _catalog.delete_module(module_id)


@router.get("/sections")
async def list_sections(
    domain: Annotated[str | None, Query()] = None,
    include_inactive: Annotated[bool, Query()] = False,
) -> dict:
    modules = await _catalog.catalog(domain=domain, include_inactive=include_inactive)
    sections = [{**s, "module_name": m["name"]} for m in modules for s in m["sections"]]
    return {"sections": sections, "count": len(sections)}


@router.get("/sections/{section_id}")
async def get_section(section_id: str) -> dict:
    return await _catalog.get_section(section_id)


@router.post("/sections", status_code=status.HTTP_201_CREATED)
async def create_section(body: SectionCreate) -> dict:
    return await _catalog.create_section(body)


@router.patch("/sections/{section_id}")
async def update_section(section_id: str, body: SectionUpdate) -> dict:
    return await _catalog.update_section(section_id, body)


@router.delete("/sections/{section_id}")
async def delete_section(section_id: str) -> dict:
    return await _catalog.delete_section(section_id)


# Registered before /{report_id} below (same reason as /config-schema) so
# "/reports/scope-options" isn't matched as a report_id lookup.
@router.get("/scope-options")
async def report_scope_options() -> dict:
    """Live-queried options for the report wizard's Analysis-scope step --
    not a hardcoded list, since platforms/brands/categories/products/sellers
    all come from whatever has actually been scraped so far."""
    db = get_db()
    platforms = sorted({p for p in await db["products"].distinct("platform") if p})
    brands = sorted({b for b in await db["products"].distinct("brand") if b})
    categories = sorted({c for c in await db["products"].distinct("category") if c})

    products: list[dict] = []
    cursor = db["products"].find({}, {"_id": 0, "platform": 1, "product_id": 1, "title": 1}).limit(500)
    async for p in cursor:
        products.append({"id": p.get("product_id"), "platform": p.get("platform"), "name": p.get("title")})

    sellers: list[dict] = []
    cursor = db["retailers"].find(
        {}, {"_id": 0, "platform": 1, "retailer_id": 1, "retailer_name": 1, "seller": 1}
    ).limit(500)
    async for r in cursor:
        seller_info = r.get("seller") or {}
        name = seller_info.get("seller_name") or r.get("retailer_name") or r.get("platform")
        sellers.append({"id": r.get("retailer_id"), "platform": r.get("platform"), "name": name})

    return {"platforms": platforms, "brands": brands, "categories": categories,
            "products": products, "sellers": sellers}


# ── reports ─────────────────────────────────────────────────────────────────

@router.post("", response_model=ReportResponse, status_code=status.HTTP_202_ACCEPTED)
async def create_report(request: ReportRequest) -> ReportResponse:
    doc = await _report_service.create_report(request)
    return _to_response(doc)


@router.get("", response_model=ReportListResponse)
async def list_reports(
    tenant_id: Annotated[str | None, Query()] = None,
    project_id: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ReportListResponse:
    docs = await _reports.list(tenant_id, project_id, limit)
    return ReportListResponse(reports=[_to_response(d) for d in docs], count=len(docs))


@router.get("/{report_id}", response_model=ReportResponse)
async def get_report(
    report_id: str,
    tenant_id: Annotated[str | None, Query()] = None,
    project_id: Annotated[str | None, Query()] = None,
) -> ReportResponse:
    return _to_response(await _load_report(report_id, tenant_id, project_id))


@router.get("/{report_id}/insights")
async def get_report_insights(report_id: str) -> dict:
    await _load_report(report_id)
    rows = await _insights.for_report(report_id)
    return {"report_id": report_id, "count": len(rows), "insights": rows}


@router.get("/{report_id}/metrics")
async def get_report_metrics(report_id: str) -> dict:
    doc = await _load_report(report_id)
    summary_id = doc.get("summary_id")
    summary = await _summaries.get(summary_id) if summary_id else None
    if summary is None:
        return {"report_id": report_id, "summary_id": summary_id, "metrics": {}}
    return {
        "report_id": report_id,
        "summary_id": summary_id,
        "metric_index": summary.get("metric_index", {}),
        "sentiment_summary": summary.get("sentiment_summary", {}),
        "brand_metrics": summary.get("brand_metrics", []),
        "topic_summary": summary.get("topic_summary", []),
        "complaint_summary": summary.get("complaint_summary", []),
        "risk_summary": summary.get("risk_summary", []),
        "engagement_summary": summary.get("engagement_summary", {}),
        "channel_summary": summary.get("channel_summary", []),
        "influencer_summary": summary.get("influencer_summary", {}),
        "promotion_summary": summary.get("promotion_summary", []),
        "aftersales_summary": summary.get("aftersales_summary", []),
        "whitespace_summary": summary.get("whitespace_summary", []),
        "outlook_summary": summary.get("outlook_summary", {}),
        "media_summary": summary.get("media_summary", {}),
        "pricing_summary": summary.get("pricing_summary", []),
        "availability_summary": summary.get("availability_summary", []),
        "seller_summary": summary.get("seller_summary", []),
        "data_coverage": summary.get("data_coverage", {}),
        "data_quality": summary.get("data_quality", {}),
    }


# ── a report's own sections ──────────────────────────────────────────────────

@router.get("/{report_id}/sections")
async def get_report_sections(report_id: str) -> dict:
    """The report's sections in order, the sections it can still add, and
    the catalog modules for its report type."""
    await _load_report(report_id)
    return await _catalog.report_configuration(report_id)


@router.post("/{report_id}/sections")
async def add_report_sections(report_id: str, body: ReportSectionsAdd) -> dict:
    """Add sections (appended in the given order). Sections the report
    already has are skipped and listed in ``skipped_duplicates``."""
    await _load_report(report_id)
    return await _catalog.add_to_report(report_id, body)


@router.put("/{report_id}/sections/order")
async def reorder_report_sections(report_id: str, body: ReportSectionsReorder) -> dict:
    await _load_report(report_id)
    return await _catalog.reorder_report_sections(report_id, body.section_ids)


@router.patch("/{report_id}/sections/{section_id}")
async def update_report_section(report_id: str, section_id: str, body: ReportSectionUpdate) -> dict:
    await _load_report(report_id)
    return await _catalog.update_report_section(report_id, section_id, body)


@router.delete("/{report_id}/sections/{section_id}")
async def remove_report_section(report_id: str, section_id: str) -> dict:
    await _load_report(report_id)
    return await _catalog.remove_from_report(report_id, section_id)


@router.post("/{report_id}/regenerate", response_model=ReportResponse,
             status_code=status.HTTP_202_ACCEPTED)
async def regenerate_report(report_id: str) -> ReportResponse:
    await _load_report(report_id)
    return _to_response(await _report_service.regenerate(report_id))


def _local_artifact(report_id: str, stored: str | None) -> Path | None:
    """This machine's file for a stored artifact path. A Docker worker records
    its own path (``/app/local_data/reports/<id>/report.pdf``) for a file that
    a natively running API sees under its own report_export_dir, and vice
    versa (same idea as app/orchestrator/export_files.resolve_export)."""
    if not stored:
        return None
    path = Path(stored)
    if path.is_file():
        return path
    path = Path(settings.report_export_dir) / report_id / PurePosixPath(stored.replace("\\", "/")).name
    return path if path.is_file() else None


async def _download(report_id: str, file_type: str, media_type: str, filename: str):
    await _load_report(report_id)
    art = await _artifacts.get_by_type(report_id, file_type)
    path = _local_artifact(report_id, art.get("path")) if art else None
    if path is None:
        raise ArtifactNotFoundError(f"{file_type} artifact not available for '{report_id}'")
    return FileResponse(path, media_type=media_type, filename=filename)


@router.get("/{report_id}/download/pdf")
async def download_pdf(report_id: str):
    return await _download(report_id, "pdf", "application/pdf", f"{report_id}.pdf")


@router.get("/{report_id}/download/excel")
async def download_excel(report_id: str):
    return await _download(
        report_id, "xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        f"{report_id}.xlsx")


@router.get("/{report_id}/download/pptx")
async def download_pptx(report_id: str):
    return await _download(
        report_id, "pptx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        f"{report_id}.pptx")
