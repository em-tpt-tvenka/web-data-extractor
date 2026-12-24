"""Report Guidance Knowledge Base API: upload reference reports/templates,
review their drafted spec, and approve one for use in report generation.

Same isolation note as app/reporting/api/routes.py: no auth layer, so
tenant_id/project_id are optional scoping fields, not an identity.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, File, Form, Query, UploadFile, status

from app.reporting.schemas.report_guidance import GuidanceDocumentOut, GuidanceSpecOut
from app.reporting.services.guidance_service import GuidanceService

router = APIRouter(prefix="/reports/guidance", tags=["report-guidance"])

_guidance = GuidanceService()


def _document_out(doc: dict) -> GuidanceDocumentOut:
    return GuidanceDocumentOut(
        document_id=doc["_id"], tenant_id=doc.get("tenant_id"), project_id=doc.get("project_id"),
        report_type=doc["report_type"], filename=doc["filename"], status=doc["status"],
        error=doc.get("error"), created_at=doc["created_at"], updated_at=doc["updated_at"],
    )


def _spec_out(spec: dict) -> GuidanceSpecOut:
    return GuidanceSpecOut(
        spec_id=spec["_id"], document_id=spec["document_id"], tenant_id=spec.get("tenant_id"),
        project_id=spec.get("project_id"), report_type=spec["report_type"], version=spec["version"],
        status=spec["status"], sections=spec.get("sections") or [],
        kpi_definitions=spec.get("kpi_definitions") or [],
        methodology_notes=spec.get("methodology_notes") or "",
        created_at=spec["created_at"], updated_at=spec["updated_at"], approved_at=spec.get("approved_at"),
    )


@router.post("/documents", response_model=GuidanceDocumentOut, status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    file: Annotated[UploadFile, File()],
    report_type: Annotated[str, Form()],
    tenant_id: Annotated[str | None, Form()] = None,
    project_id: Annotated[str | None, Form()] = None,
) -> GuidanceDocumentOut:
    content = await file.read()
    doc = await _guidance.upload(
        tenant_id=tenant_id, project_id=project_id, report_type=report_type,
        filename=file.filename or "document", content=content,
    )
    return _document_out(doc)


@router.get("/documents", response_model=list[GuidanceDocumentOut])
async def list_documents(
    tenant_id: str | None = Query(None), project_id: str | None = Query(None),
    report_type: str | None = Query(None),
) -> list[GuidanceDocumentOut]:
    docs = await _guidance.list_documents(tenant_id=tenant_id, project_id=project_id, report_type=report_type)
    return [_document_out(d) for d in docs]


@router.get("/documents/{document_id}", response_model=GuidanceDocumentOut)
async def get_document(document_id: str) -> GuidanceDocumentOut:
    return _document_out(await _guidance.get_document(document_id))


@router.get("/specs", response_model=list[GuidanceSpecOut])
async def list_specs(
    tenant_id: str | None = Query(None), project_id: str | None = Query(None),
    report_type: str | None = Query(None), status: str | None = Query(None),
) -> list[GuidanceSpecOut]:
    specs = await _guidance.list_specs(
        tenant_id=tenant_id, project_id=project_id, report_type=report_type, status=status)
    return [_spec_out(s) for s in specs]


@router.get("/specs/{spec_id}", response_model=GuidanceSpecOut)
async def get_spec(spec_id: str) -> GuidanceSpecOut:
    return _spec_out(await _guidance.get_spec(spec_id))


@router.post("/specs/{spec_id}/approve", response_model=GuidanceSpecOut)
async def approve_spec(spec_id: str) -> GuidanceSpecOut:
    return _spec_out(await _guidance.approve_spec(spec_id))


@router.post("/reembed")
async def reembed(
    tenant_id: str | None = Query(None), project_id: str | None = Query(None),
    report_type: str | None = Query(None),
) -> dict:
    """Idempotent backfill: embeds every chunk with no embedding yet, or one
    stamped with a different model/dimensions than currently configured.
    Never deletes or re-drafts a document/spec. Omit all three params to
    cover every scope."""
    return await _guidance.trigger_reembed(
        tenant_id=tenant_id, project_id=project_id, report_type=report_type)
