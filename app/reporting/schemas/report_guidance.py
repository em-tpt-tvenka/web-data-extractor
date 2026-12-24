"""Report Guidance Knowledge Base: uploaded reference documents, the
versioned structured spec drafted from each, and its retrieval chunks.

GUIDANCE (these models) says how a report should be structured and which KPIs
it defines; it never supplies facts. Generation still computes every number
from ``ReportSummary.metric_index`` (see app/reporting/llm/response_validator.py) --
a spec only says which sections to render and how, never a value to show.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class GuidanceDocumentStatus(str, Enum):
    pending = "pending"
    parsing = "parsing"
    ready = "ready"
    failed = "failed"


class GuidanceSpecStatus(str, Enum):
    draft = "draft"
    approved = "approved"
    deprecated = "deprecated"


class RenderMode(str, Enum):
    # Narrated by the LLM over computed metrics/evidence (the existing
    # section pipeline). ``verbatim``: rendered directly from this spec's own
    # text, no LLM call -- for methodology/glossary-style content where the
    # only acceptable source is the approved document itself.
    llm = "llm"
    verbatim = "verbatim"


class KpiDefinition(BaseModel):
    name: str
    formula: str
    denominator: str | None = None
    eligibility_rule: str | None = None
    notes: str | None = None


class GuidanceSectionSpec(BaseModel):
    """One section the approved template expects.

    ``handler_id``: the existing catalog handler (app/reporting/catalog/
    handlers.py) this corresponds to, when known -- the link a mandatory
    section is enforced through. Left ``None`` when the document describes a
    section the catalog has no handler for yet (an unsupported capability).
    """
    name: str
    render_mode: RenderMode = RenderMode.llm
    required: bool = False
    handler_id: str | None = None
    # e.g. "category": render once per selected category instead of once.
    repeat_over: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    # ``render_mode=verbatim`` source text (methodology/glossary copy).
    verbatim_text: str | None = None


class GuidanceDocumentOut(BaseModel):
    document_id: str
    tenant_id: str | None
    project_id: str | None
    report_type: str
    filename: str
    status: GuidanceDocumentStatus
    error: str | None = None
    created_at: str
    updated_at: str


class GuidanceSpecOut(BaseModel):
    spec_id: str
    document_id: str
    tenant_id: str | None
    project_id: str | None
    report_type: str
    version: int
    status: GuidanceSpecStatus
    sections: list[GuidanceSectionSpec]
    kpi_definitions: list[KpiDefinition]
    methodology_notes: str
    created_at: str
    updated_at: str
    approved_at: str | None = None
