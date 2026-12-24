"""Background guidance-document ingestion on the existing Celery/Redis
infrastructure -- same pattern as app/reporting/workers/report_tasks.py."""

from __future__ import annotations

import asyncio

from app.core.logging import get_logger
from app.reporting.services.guidance_service import GuidanceService
from app.storage.database import ensure_indexes
from app.workers.celery_app import celery_app

_log = get_logger("reporting.guidance.worker")


async def _run(document_id: str) -> None:
    await ensure_indexes()
    await GuidanceService().run_ingestion(document_id)


@celery_app.task(
    name="reporting.ingest_guidance_document",
    bind=True,
    max_retries=2,
    default_retry_delay=30,
)
def run_guidance_ingestion_task(self, document_id: str) -> str:
    _log.info("event=guidance_task_start document_id=%s task_id=%s", document_id, self.request.id)
    try:
        asyncio.run(_run(document_id))
    except Exception as exc:  # pragma: no cover - retried
        _log.exception("event=guidance_task_error document_id=%s", document_id)
        raise self.retry(exc=exc)
    _log.info("event=guidance_task_end document_id=%s", document_id)
    return document_id


async def _run_reembed(tenant_id: str | None, project_id: str | None, report_type: str | None) -> dict:
    await ensure_indexes()
    return await GuidanceService().reembed(tenant_id=tenant_id, project_id=project_id, report_type=report_type)


@celery_app.task(
    name="reporting.reembed_guidance_chunks",
    bind=True,
    max_retries=1,
    default_retry_delay=30,
)
def run_guidance_reembed_task(
    self, tenant_id: str | None, project_id: str | None, report_type: str | None,
) -> dict:
    """Idempotent backfill, routed to the maintenance queue (not the ingestion
    pipeline) -- safe to retry once since re-running it on already-current
    chunks is a no-op (see GuidanceService.reembed)."""
    _log.info("event=guidance_reembed_task_start tenant_id=%s project_id=%s report_type=%s task_id=%s",
              tenant_id, project_id, report_type, self.request.id)
    try:
        result = asyncio.run(_run_reembed(tenant_id, project_id, report_type))
    except Exception as exc:  # pragma: no cover - retried
        _log.exception("event=guidance_reembed_task_error")
        raise self.retry(exc=exc)
    _log.info("event=guidance_reembed_task_end result=%s", result)
    return result
