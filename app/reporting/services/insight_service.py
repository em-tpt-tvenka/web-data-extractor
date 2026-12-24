"""Generate, validate and persist section insights.

For each requested section the service tries the configured LLM provider; on any
failure, or when no provider is configured, it uses the deterministic narrator.
Either way the result is validated for schema + evidence traceability before an
``Insight`` is stored, and each insight records whether it came from the LLM or
the fallback.
"""

from __future__ import annotations

from app.core import identifiers
from app.core.config import settings
from app.core.logging import get_logger
from app.reporting import PROMPT_VERSION
from app.reporting.constants import SECTION_EXECUTIVE_SUMMARY, SECTION_RECOMMENDATIONS
from app.reporting.llm import fallback_provider
from app.reporting.llm.base import BaseLLMProvider, LLMError
from app.reporting.llm.factory import get_provider_chain
from app.reporting.library import LibraryModule, is_module_handler, metric_key
from app.reporting.llm.prompt_manager import SECTION_SPECS, build_context, render, render_library
from app.reporting.llm.response_validator import ValidatedSection, validate_section
from app.reporting.repositories.insight_repository import InsightRepository
from app.reporting.schemas.report_insight import Insight, SectionInsightOut
from app.reporting.schemas.report_summary import ReportSummary
from app.reporting.utils.report_helpers import now_iso

_log = get_logger("reporting.insights")


class InsightGenerationResult:
    def __init__(self) -> None:
        self.insights: list[Insight] = []
        self.provider_label: str = "fallback"
        self.sections_via_llm: list[str] = []
        self.sections_via_fallback: list[str] = []


def _provider_model(name: str | None) -> str | None:
    name = (name or settings.llm_provider or "fallback").lower()
    return {
        "ollama": settings.ollama_model,
        "gemini": settings.gemini_model,
        "openrouter": settings.openrouter_model,
        "groq": settings.groq_model,
    }.get(name)


class InsightService:
    def __init__(self) -> None:
        self.repo = InsightRepository()

    async def generate(
        self,
        report_id: str,
        summary: ReportSummary,
        sections: list[str],
        *,
        llm_provider: str | None = None,
        persist: bool = True,
        modules: list[LibraryModule] | None = None,
        guidance_context: dict | None = None,
    ) -> InsightGenerationResult:
        result = InsightGenerationResult()
        chain = get_provider_chain(llm_provider)
        result.provider_label = (
            f"{chain[0].name}:{_provider_model(chain[0].name)}" if chain else "fallback"
        )

        # Built-in handlers by id (narrative sections only: a section with no
        # backing data, or no SECTION_SPECS entry at all -- e.g. a
        # metrics-only scorecard -- is skipped, never fabricating a
        # narrative), then module sections (library / user-built) keyed by
        # their module id. Executive summary runs last (if requested at
        # all), grounded in the already-validated findings from every other
        # section generated below, rather than independently re-deriving its
        # own view of the same raw metrics from scratch.
        ordered = [s for s in sections if s != SECTION_EXECUTIVE_SUMMARY]
        if SECTION_EXECUTIVE_SUMMARY in sections:
            ordered.append(SECTION_EXECUTIVE_SUMMARY)
        jobs = [(s, None) for s in ordered
                if s in SECTION_SPECS and not is_module_handler(s) and s not in summary.unsupported_sections]
        jobs += [(m.module_id, m) for m in {m.module_id: m for m in modules or []}.values()]

        validated_so_far: list[dict] = []
        for section, module in jobs:
            if module is not None:
                validated, via_llm, used = await self._run_library(module, summary, chain)
            else:
                prior = validated_so_far if section == SECTION_EXECUTIVE_SUMMARY else None
                validated, via_llm, used = await self._run_section(
                    section, summary, chain, prior_insights=prior, guidance_context=guidance_context)
            (result.sections_via_llm if via_llm else result.sections_via_fallback).append(section)
            model = _provider_model(used.name) if used else None
            new_insights = self._to_insights(
                section, validated, report_id, summary,
                source="llm" if via_llm else "deterministic_fallback", model=model)
            result.insights.extend(new_insights)
            validated_so_far.extend(i.model_dump() for i in new_insights)

        if persist and result.insights:
            await self.repo.save_many(result.insights)
        _log.info("event=insights_generated report_id=%s total=%d via_llm=%d",
                  report_id, len(result.insights), len(result.sections_via_llm))
        return result

    async def _run_section(
        self, section, summary, chain: list[BaseLLMProvider],
        *, prior_insights: list[dict] | None = None, guidance_context: dict | None = None,
    ) -> tuple[ValidatedSection, bool, BaseLLMProvider | None]:
        _, model_cls = SECTION_SPECS[section]
        schema = model_cls.model_json_schema()
        context = build_context(
            section, summary, prior_insights=prior_insights, guidance_context=guidance_context)

        for provider in chain:
            try:
                prompt = render(section, context, schema)
                raw = await provider.generate_structured(prompt, schema)
                validated = validate_section(section, raw, summary)
                if validated.ok:
                    return validated, True, provider
                _log.warning("event=llm_output_rejected provider=%s section=%s reason=%s",
                             provider.name, section, validated.reason)
            except LLMError as exc:
                _log.warning("event=llm_failed provider=%s section=%s error=%s "
                             "message=trying next provider in chain",
                             provider.name, section, exc)

        # Deterministic fallback (always schema-valid and metric-backed).
        raw = fallback_provider.build(section, summary)
        return validate_section(section, raw, summary), False, None

    async def _run_library(
        self, module: LibraryModule, summary: ReportSummary, chain: list[BaseLLMProvider]
    ) -> tuple[ValidatedSection, bool, BaseLLMProvider | None]:
        """Narrative for a module section: the module's analysis prompt over
        its computed result; its computed insights otherwise."""
        section = module.module_id
        res = summary.module_results.get(section) or {}
        if res.get("status") != "ok":
            return ValidatedSection(ok=True, section=section, items=[]), False, None
        schema = SectionInsightOut.model_json_schema()
        context = {
            "module": module.name,
            "report_filters": summary.filters.model_dump(),
            "records_analysed": res.get("records_analysed"),
            "kpis": res.get("kpis"),
            "table": res.get("table"),
            "method_notes": res.get("notes"),
            "example_mentions": [e.get("text") for e in res.get("evidence") or []],
            "available_metric_ids": [metric_key(section, k["metric_id"]) for k in res.get("kpis") or []],
        }
        for provider in chain:
            try:
                raw = await provider.generate_structured(
                    render_library(module.prompt, context, schema), schema)
                validated = validate_section(section, raw, summary, SectionInsightOut)
                if validated.ok:
                    return validated, True, provider
                _log.warning("event=llm_output_rejected provider=%s section=%s reason=%s",
                             provider.name, section, validated.reason)
            except LLMError as exc:
                _log.warning("event=llm_failed provider=%s section=%s error=%s",
                             provider.name, section, exc)
        raw = {"headline": "", "points": [
            {"title": p["title"], "observation": p["observation"],
             "business_implication": p.get("business_implication"),
             "supporting_metric_ids": p.get("supporting_metric_ids") or [],
             "supporting_evidence_ids": []} for p in res.get("insights") or []]}
        return validate_section(section, raw, summary, SectionInsightOut), False, None

    def _to_insights(self, section, validated: ValidatedSection, report_id,
                     summary: ReportSummary, *, source, model) -> list[Insight]:
        now = now_iso()
        out: list[Insight] = []
        for item in validated.items:
            if section == SECTION_RECOMMENDATIONS:
                out.append(Insight(
                    _id=identifiers.insight_id(),
                    tenant_id=summary.tenant_id, project_id=summary.project_id,
                    report_id=report_id, summary_id=summary.id, section=section,
                    title=item.get("area", "Recommendation"),
                    observation=item.get("recommendation", ""),
                    recommendation=item.get("recommendation"),
                    priority=item.get("priority"), impact=item.get("impact"),
                    effort=item.get("effort"),
                    supporting_metric_ids=item.get("supporting_metric_ids", []),
                    supporting_evidence_ids=item.get("supporting_evidence_ids", []),
                    validation_status=item.get("validation_status", "validated"),
                    validation_notes=item.get("validation_notes", []),
                    success_kpi=item.get("success_kpi"),
                    source=source, model=model, prompt_version=PROMPT_VERSION,
                    created_at=now,
                ))
            else:
                out.append(Insight(
                    _id=identifiers.insight_id(),
                    tenant_id=summary.tenant_id, project_id=summary.project_id,
                    report_id=report_id, summary_id=summary.id, section=section,
                    title=item.get("title", ""),
                    observation=item.get("observation", ""),
                    business_implication=item.get("business_implication"),
                    supporting_metric_ids=item.get("supporting_metric_ids", []),
                    supporting_evidence_ids=item.get("supporting_evidence_ids", []),
                    validation_status=item.get("validation_status", "validated"),
                    validation_notes=item.get("validation_notes", []),
                    source=source, model=model, prompt_version=PROMPT_VERSION,
                    created_at=now,
                ))
        return out
