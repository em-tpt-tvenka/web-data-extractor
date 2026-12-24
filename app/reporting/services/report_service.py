"""End-to-end report orchestration.

Summary generation and report generation are separate internally: a report
reuses a compatible stored summary when possible, otherwise builds one. The
pipeline advances an explicit status (``report_repository``) so a failure in one
stage (e.g. PDF) does not discard completed work, and a report is always
produced — with a deterministic narrative if no LLM is available.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.core import identifiers
from app.core.config import settings
from app.core.exceptions import ReportNotFoundError, SummaryNotFoundError
from app.core.logging import get_logger
from app.reporting.catalog.handlers import domain_of_summary_type
from app.reporting.constants import (
    PRICING_SUMMARY_TYPES,
    OutputFormat,
    ReportStatus,
)
from app.reporting.generators.chart_generator import ChartGenerator
from app.reporting.guidance.retrieval_service import GuidanceRetrievalService
from app.reporting.generators.excel_generator import ExcelReportGenerator
from app.reporting.generators.pdf_generator import PdfReportGenerator
from app.reporting.generators.pptx_generator import PptxReportGenerator
from app.reporting.library import resolve_module
from app.reporting.repositories.artifact_repository import ArtifactRepository
from app.reporting.repositories.insight_repository import InsightRepository
from app.reporting.repositories.report_repository import ReportRepository
from app.reporting.repositories.summary_repository import SummaryRepository
from app.reporting.schemas.report_request import ReportRequest, SummaryFiltersIn
from app.reporting.schemas.report_summary import ReportSummary
from app.reporting.services.insight_service import InsightService
from app.reporting.services.report_summary_service import ReportSummaryService
from app.reporting.services.section_catalog_service import SectionCatalogService, ensure_catalog
from app.reporting.utils.report_helpers import now_iso

_log = get_logger("reporting.report")
_INLINE_TASKS: set[asyncio.Task] = set()


class ReportService:
    def __init__(self) -> None:
        self.reports = ReportRepository()
        self.summaries = SummaryRepository()
        self.insights_repo = InsightRepository()
        self.artifacts = ArtifactRepository()
        self.summary_service = ReportSummaryService()
        self.insight_service = InsightService()
        self.catalog = SectionCatalogService()
        self.guidance = GuidanceRetrievalService()

    # ── creation / dispatch ────────────────────────────────────────────────

    async def create_report(self, request: ReportRequest) -> dict:
        await ensure_catalog()
        # Validated against the database catalog before anything is stored:
        # an unknown / inactive / other-domain section is a 404/422 here.
        # No sections requested = the domain's featured catalog sections.
        chosen = await self.catalog.sections_for_new_report(
            request.summary_type.value, request.include_sections)
        chosen = await self._apply_mandatory_guidance(request, chosen)
        sections = [s["section_id"] for s in chosen]
        report_id = identifiers.report_id()
        doc = {
            "_id": report_id,
            "tenant_id": request.tenant_id,
            "project_id": request.project_id,
            "report_type": request.report_type.value,
            "status": ReportStatus.pending.value,
            "summary_id": request.summary_id,
            "request": request.model_dump(mode="json"),
            "include_sections": sections,
            "output_formats": [f.value for f in request.output_formats],
            "llm": {"provider": (request.llm_provider or settings.llm_provider)},
            "artifacts": {},
            "insight_count": 0,
            "unsupported_sections": {},
            "error": None,
            "created_at": now_iso(),
            "completed_at": None,
        }
        await self.reports.create(doc)
        await self.catalog.attach_new_report(report_id, chosen)
        self._dispatch(report_id)
        _log.info("event=report_created report_id=%s executor=%s",
                  report_id, settings.job_executor)
        return doc

    def _dispatch(self, report_id: str) -> None:
        if settings.job_executor == "inline":
            task = asyncio.create_task(self._run_safe(report_id))
            _INLINE_TASKS.add(task)
            task.add_done_callback(_INLINE_TASKS.discard)
            return
        from app.reporting.workers.report_tasks import run_report_task
        run_report_task.delay(report_id)

    async def _run_safe(self, report_id: str) -> None:
        try:
            await self.run_report(report_id)
        except Exception:
            _log.exception("event=report_crashed report_id=%s", report_id)

    async def _apply_mandatory_guidance(self, request: ReportRequest, chosen: list[dict]) -> list[dict]:
        """Force-include any catalog section backing a required guidance
        handler that the request's own selection left out -- a mandatory
        section must never silently disappear. No-op when the feature is
        disabled or no approved spec applies to this scope."""
        spec = await self.guidance.resolve_spec(
            request.report_type.value, request.tenant_id, request.project_id)
        mandatory = self.guidance.mandatory_handler_ids(spec)
        missing = mandatory - {s["handler"] for s in chosen}
        if not missing:
            return chosen
        domain = domain_of_summary_type(request.summary_type.value)
        by_handler = {s["handler"]: s for s in await self.catalog.ordered_sections(domain)}
        have_ids = {s["section_id"] for s in chosen}
        added = []
        for handler_id in missing:
            section = by_handler.get(handler_id)
            if section is None:
                _log.warning("event=mandatory_guidance_section_unavailable handler=%s", handler_id)
            elif section["section_id"] not in have_ids:
                added.append(section)
        return chosen + added

    async def _guidance_context(self, request: ReportRequest) -> dict | None:
        """Supplementary how-to-report context for the LLM prompt: KPI
        definitions/methodology from the approved spec plus scope-matched
        narrative chunks. ``None`` when disabled or no approved spec applies
        -- existing report generation is then byte-for-byte unaffected."""
        spec = await self.guidance.resolve_spec(
            request.report_type.value, request.tenant_id, request.project_id)
        if not spec:
            return None
        chunks = await self.guidance.retrieve_chunks(
            request.report_type.value, request.tenant_id, request.project_id,
            query_text=f"{request.summary_type.value} report guidance methodology")
        return {
            "kpi_definitions": spec.get("kpi_definitions") or [],
            "methodology_notes": spec.get("methodology_notes") or "",
            "supplementary_guidance": chunks,
        }

    # ── pipeline ────────────────────────────────────────────────────────────

    async def run_report(self, report_id: str) -> None:
        await ensure_catalog()
        doc = await self.reports.get(report_id)
        if doc is None:
            raise ReportNotFoundError(f"report '{report_id}' not found")
        request = ReportRequest.model_validate(doc["request"])

        try:
            summary = await self._resolve_summary(report_id, request)
            await self.summaries.set_report_id(summary.id, report_id)
            await self.reports.set_status(
                report_id, ReportStatus.summary_saved.value,
                summary_id=summary.id,
                unsupported_sections=summary.unsupported_sections,
            )

            is_pricing = request.summary_type.value in PRICING_SUMMARY_TYPES
            no_data = (summary.data_coverage.total_products == 0 if is_pricing
                       else summary.data_coverage.total_reviews == 0)
            if no_data:
                error = ("no products matched the requested filters" if is_pricing
                         else "no reviews matched the requested filters")
                await self.reports.set_status(
                    report_id, ReportStatus.failed.value,
                    error=error, completed_at=now_iso())
                _log.warning("event=report_no_data report_id=%s", report_id)
                return

            # The report's configured sections (database), in order, each
            # with its handler and effective settings.
            sections = await self.catalog.sections_for_run(report_id, request.summary_type.value)
            if not sections:
                await self.reports.set_status(
                    report_id, ReportStatus.failed.value,
                    error="none of this report's sections is active in the report catalog",
                    completed_at=now_iso())
                _log.warning("event=report_no_sections report_id=%s", report_id)
                return
            handlers = list(dict.fromkeys(s["handler"] for s in sections))
            # Module sections (library or user-built) run their own analysis
            # on the dataset.
            modules = [m for s in sections if (m := resolve_module(s)) is not None]
            if modules:
                summary = await self.summary_service.ensure_module_results(
                    summary, self._filters(request), modules)

            guidance_context = await self._guidance_context(request)

            await self.reports.set_status(report_id, ReportStatus.llm_generating.value)
            gen = await self.insight_service.generate(
                report_id, summary, handlers, llm_provider=request.llm_provider, modules=modules,
                guidance_context=guidance_context)

            await self.reports.set_status(report_id, ReportStatus.generating_files.value)
            artifacts, failures = await self._generate_files(
                report_id, request, summary, gen.insights, sections)

            status = (ReportStatus.partially_completed if failures
                      else ReportStatus.completed).value
            await self.reports.update(
                report_id,
                status=status,
                artifacts=artifacts,
                insight_count=len(gen.insights),
                llm={"provider": gen.provider_label,
                     "sections_via_llm": gen.sections_via_llm,
                     "sections_via_fallback": gen.sections_via_fallback},
                error="; ".join(failures) or None,
                completed_at=now_iso(),
            )
            _log.info("event=report_done report_id=%s status=%s artifacts=%s",
                      report_id, status, list(artifacts))
        except Exception as exc:
            await self.reports.set_status(
                report_id, ReportStatus.failed.value,
                error=str(exc), completed_at=now_iso())
            _log.exception("event=report_failed report_id=%s", report_id)
            raise

    @staticmethod
    def _filters(request: ReportRequest) -> SummaryFiltersIn:
        return SummaryFiltersIn(
            tenant_id=request.tenant_id, project_id=request.project_id,
            platforms=request.platforms, brands=request.brands,
            categories=request.categories, products=request.products,
            sellers=request.sellers, date_range=request.date_range,
        )

    async def _resolve_summary(self, report_id: str, request: ReportRequest) -> ReportSummary:
        if request.summary_id:
            existing = await self.summaries.get(request.summary_id)
            if existing is None:
                raise SummaryNotFoundError(f"summary '{request.summary_id}' not found")
            return ReportSummary.model_validate(existing)
        summary, _reused = await self.summary_service.get_or_create(
            self._filters(request), request.summary_type.value)
        return summary

    async def _generate_files(self, report_id, request, summary, insights, sections):
        out_dir = Path(settings.report_export_dir) / report_id
        insight_dicts = [i.model_dump() for i in insights]
        formats = {f.value for f in request.output_formats}
        artifacts: dict[str, str] = {}
        failures: list[str] = []
        default_title = ("Pricing & Competitive Intelligence Report"
                          if request.summary_type.value in PRICING_SUMMARY_TYPES
                          else "Retail Review Analytics Report")

        charts: dict[str, bytes] = {}
        if {OutputFormat.pdf.value, OutputFormat.pptx.value} & formats:
            is_pricing = request.summary_type.value in PRICING_SUMMARY_TYPES
            chart_fn = ChartGenerator().build_pricing if is_pricing else ChartGenerator().build_all
            try:
                charts = await asyncio.to_thread(chart_fn, summary)
            except Exception as exc:  # pragma: no cover
                _log.warning("event=charts_failed report_id=%s error=%s", report_id, exc)

        if OutputFormat.xlsx.value in formats:
            try:
                path = await asyncio.to_thread(
                    ExcelReportGenerator().generate, summary, insight_dicts,
                    out_dir / "report.xlsx", sections)
                artifacts["xlsx"] = path
                await self._save_artifact(report_id, request, "xlsx", path)
            except Exception as exc:
                failures.append(f"excel: {exc}")
                _log.exception("event=excel_failed report_id=%s", report_id)

        if OutputFormat.pdf.value in formats:
            pdf = PdfReportGenerator()
            if not pdf.available:
                failures.append("pdf: ReportLab not installed")
            else:
                try:
                    title = request.title or default_title
                    path = await asyncio.to_thread(
                        pdf.generate, summary, insight_dicts, charts,
                        out_dir / "report.pdf", title, sections)
                    artifacts["pdf"] = path
                    await self._save_artifact(report_id, request, "pdf", path)
                except Exception as exc:
                    failures.append(f"pdf: {exc}")
                    _log.exception("event=pdf_failed report_id=%s", report_id)

        if OutputFormat.pptx.value in formats:
            pptx = PptxReportGenerator()
            if not pptx.available:
                failures.append("pptx: python-pptx not installed")
            else:
                try:
                    title = request.title or default_title
                    path = await asyncio.to_thread(
                        pptx.generate, summary, insight_dicts, charts,
                        out_dir / "report.pptx", title, sections)
                    artifacts["pptx"] = path
                    await self._save_artifact(report_id, request, "pptx", path)
                except Exception as exc:
                    failures.append(f"pptx: {exc}")
                    _log.exception("event=pptx_failed report_id=%s", report_id)

        return artifacts, failures

    async def _save_artifact(self, report_id, request, file_type, path) -> None:
        p = Path(path)
        await self.artifacts.save({
            "_id": identifiers.artifact_id(),
            "report_id": report_id,
            "tenant_id": request.tenant_id,
            "project_id": request.project_id,
            "file_type": file_type,
            "path": str(p),
            "size_bytes": p.stat().st_size if p.exists() else None,
            "status": "available" if p.exists() else "missing",
            "created_at": now_iso(),
        })

    # ── regenerate ──────────────────────────────────────────────────────────

    async def regenerate(self, report_id: str) -> dict:
        doc = await self.reports.get(report_id)
        if doc is None:
            raise ReportNotFoundError(f"report '{report_id}' not found")
        await self.insights_repo.delete_for_report(report_id)
        await self.reports.set_status(report_id, ReportStatus.pending.value,
                                      error=None, completed_at=None)
        self._dispatch(report_id)
        return await self.reports.get(report_id)
