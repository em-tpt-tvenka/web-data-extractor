"""Report Guidance Knowledge Base orchestration: ingest an uploaded document
into chunks + a draft spec, and manage spec approval.

Mirrors ReportService's own inline/Celery dispatch (app/reporting/services/
report_service.py) so the same ``settings.job_executor`` switch covers both
pipelines, and advances an explicit document status the same way a report
advances ``ReportStatus`` -- a failure here never leaves a silently stuck
"pending" document.
"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime, timezone
from pathlib import Path

from app.core import identifiers
from app.core.config import settings
from app.core.exceptions import GuidanceNotFoundError, GuidanceValidationError
from app.core.logging import get_logger
from app.reporting.guidance.chunker import chunk_blocks
from app.reporting.guidance.embedding_client import embed_texts
from app.reporting.guidance.parser import parse_document
from app.reporting.guidance.spec_extractor import extract_spec_draft
from app.reporting.llm.base import LLMError
from app.reporting.repositories.guidance_repository import (
    GuidanceChunkRepository,
    GuidanceDocumentRepository,
    GuidanceSpecRepository,
)
from app.reporting.schemas.report_guidance import GuidanceDocumentStatus, GuidanceSpecStatus

_log = get_logger("reporting.guidance")
_INLINE_TASKS: set[asyncio.Task] = set()


class GuidanceService:
    def __init__(self) -> None:
        self.documents = GuidanceDocumentRepository()
        self.specs = GuidanceSpecRepository()
        self.chunks = GuidanceChunkRepository()

    # ── upload / dispatch ───────────────────────────────────────────────────

    async def upload(
        self, *, tenant_id: str | None, project_id: str | None, report_type: str,
        filename: str, content: bytes,
    ) -> dict:
        suffix = Path(filename).suffix.lower()
        if suffix not in settings.guidance_allowed_extensions:
            raise GuidanceValidationError(
                f"unsupported file type '{suffix}'; allowed: {settings.guidance_allowed_extensions}")
        if not content:
            raise GuidanceValidationError("uploaded file is empty")
        if len(content) > settings.guidance_max_file_mb * 1024 * 1024:
            raise GuidanceValidationError(f"file exceeds {settings.guidance_max_file_mb} MB limit")

        content_hash = f"sha256:{hashlib.sha256(content).hexdigest()}"
        existing = await self.documents.find_by_hash(tenant_id, project_id, report_type, content_hash)
        if existing is not None:
            _log.info("event=guidance_upload_deduped document_id=%s", existing["_id"])
            return existing

        document_id = identifiers.guidance_document_id()
        upload_dir = Path(settings.guidance_upload_dir)
        upload_dir.mkdir(parents=True, exist_ok=True)
        storage_path = upload_dir / f"{document_id}{suffix}"
        storage_path.write_bytes(content)

        doc = await self.documents.create({
            "_id": document_id, "tenant_id": tenant_id, "project_id": project_id,
            "report_type": report_type, "filename": filename, "content_hash": content_hash,
            "storage_path": str(storage_path), "status": GuidanceDocumentStatus.pending.value,
            "error": None,
        })
        self._dispatch(document_id)
        _log.info("event=guidance_uploaded document_id=%s report_type=%s", document_id, report_type)
        return doc

    def _dispatch(self, document_id: str) -> None:
        if settings.job_executor == "inline":
            task = asyncio.create_task(self._run_safe(document_id))
            _INLINE_TASKS.add(task)
            task.add_done_callback(_INLINE_TASKS.discard)
            return
        from app.reporting.workers.guidance_tasks import run_guidance_ingestion_task  # noqa: PLC0415
        run_guidance_ingestion_task.delay(document_id)

    async def _run_safe(self, document_id: str) -> None:
        try:
            await self.run_ingestion(document_id)
        except Exception:
            _log.exception("event=guidance_ingestion_crashed document_id=%s", document_id)

    # ── pipeline ────────────────────────────────────────────────────────────

    async def run_ingestion(self, document_id: str) -> None:
        doc = await self.documents.get(document_id)
        if doc is None:
            raise GuidanceNotFoundError(f"guidance document '{document_id}' not found")
        await self.documents.update(document_id, {"status": GuidanceDocumentStatus.parsing.value})
        try:
            blocks = parse_document(doc["storage_path"], doc["filename"])
            chunks = chunk_blocks(
                blocks, chunk_words=settings.guidance_chunk_words,
                overlap_words=settings.guidance_chunk_overlap_words)

            await self.chunks.delete_for_document(document_id)
            embeddings: list[list[float]] = []
            if chunks and settings.guidance_semantic_retrieval_enabled:
                try:
                    embeddings = await embed_texts([c.text for c in chunks])
                except LLMError as exc:
                    _log.warning("event=guidance_embedding_unavailable document_id=%s provider=%s error=%s",
                                document_id, settings.guidance_embedding_provider, exc)
            await self.chunks.insert_many([{
                "_id": identifiers.guidance_chunk_id(),
                "document_id": document_id, "tenant_id": doc["tenant_id"],
                "project_id": doc["project_id"], "report_type": doc["report_type"],
                "heading_path": c.heading_path, "text": c.text, "chunk_index": c.chunk_index,
                "embedding": embeddings[i] if i < len(embeddings) else None,
                "embedding_model": settings.guidance_embedding_model if i < len(embeddings) else None,
                "embedding_dimensions": settings.guidance_embedding_dimensions if i < len(embeddings) else None,
            } for i, c in enumerate(chunks)])

            draft = await extract_spec_draft(doc["report_type"], blocks)
            version = await self.specs.latest_version(
                doc["tenant_id"], doc["project_id"], doc["report_type"]) + 1
            await self.specs.create({
                "_id": identifiers.guidance_spec_id(), "document_id": document_id,
                "tenant_id": doc["tenant_id"], "project_id": doc["project_id"],
                "report_type": doc["report_type"], "version": version,
                "status": GuidanceSpecStatus.draft.value, "approved_at": None,
                **draft,
            })
            await self.documents.update(
                document_id, {"status": GuidanceDocumentStatus.ready.value, "error": None})
            _log.info("event=guidance_ingested document_id=%s chunks=%d version=%d",
                      document_id, len(chunks), version)
        except Exception as exc:
            await self.documents.update(
                document_id, {"status": GuidanceDocumentStatus.failed.value, "error": str(exc)})
            _log.exception("event=guidance_ingestion_failed document_id=%s", document_id)
            raise

    # ── reads ───────────────────────────────────────────────────────────────

    _STUCK_STATUSES = {GuidanceDocumentStatus.pending.value, GuidanceDocumentStatus.parsing.value}

    async def _reconcile_stale(self, doc: dict) -> dict:
        """A document still pending/parsing past guidance_stuck_after_minutes
        has no worker left that will ever finish it -- flip it to a clear
        failure instead of leaving it stuck with no explanation. Checked
        lazily wherever a document is read, so it needs no Celery beat."""
        if doc["status"] not in self._STUCK_STATUSES:
            return doc
        updated = datetime.fromisoformat(doc["updated_at"])
        age_minutes = (datetime.now(timezone.utc) - updated).total_seconds() / 60
        if age_minutes < settings.guidance_stuck_after_minutes:
            return doc
        _log.warning("event=guidance_ingestion_stuck document_id=%s age_minutes=%.1f", doc["_id"], age_minutes)
        return await self.documents.update(doc["_id"], {
            "status": GuidanceDocumentStatus.failed.value,
            "error": f"ingestion did not complete within {settings.guidance_stuck_after_minutes} minutes "
                     "(no worker may have been available) -- re-upload to retry",
        })

    async def list_documents(self, *, tenant_id: str | None = None, project_id: str | None = None,
                             report_type: str | None = None) -> list[dict]:
        docs = await self.documents.list(tenant_id=tenant_id, project_id=project_id, report_type=report_type)
        return [await self._reconcile_stale(d) for d in docs]

    async def get_document(self, document_id: str) -> dict:
        doc = await self.documents.get(document_id)
        if doc is None:
            raise GuidanceNotFoundError(f"guidance document '{document_id}' not found")
        return await self._reconcile_stale(doc)

    async def list_specs(self, *, tenant_id: str | None = None, project_id: str | None = None,
                         report_type: str | None = None, status: str | None = None) -> list[dict]:
        return await self.specs.list(
            tenant_id=tenant_id, project_id=project_id, report_type=report_type, status=status)

    async def get_spec(self, spec_id: str) -> dict:
        spec = await self.specs.get(spec_id)
        if spec is None:
            raise GuidanceNotFoundError(f"guidance spec '{spec_id}' not found")
        return spec

    # ── approval ────────────────────────────────────────────────────────────

    async def approve_spec(self, spec_id: str) -> dict:
        spec = await self.get_spec(spec_id)
        if spec["status"] != GuidanceSpecStatus.draft.value:
            raise GuidanceValidationError(f"spec '{spec_id}' is '{spec['status']}', not 'draft'")
        return await self.specs.approve(spec_id)

    # ── re-embed / backfill ─────────────────────────────────────────────────

    async def trigger_reembed(self, *, tenant_id: str | None = None, project_id: str | None = None,
                              report_type: str | None = None) -> dict:
        """Dispatches the same way upload ingestion does (``settings.job_executor``):
        inline mode awaits ``reembed`` directly and returns its real counts;
        celery mode hands it to a worker on the same app-specific maintenance
        queue and returns immediately. Safe to call repeatedly -- ``reembed``
        only ever touches chunks that are missing or stale for the currently
        configured model, never documents or specs."""
        if settings.job_executor == "inline":
            return await self.reembed(tenant_id=tenant_id, project_id=project_id, report_type=report_type)
        from app.reporting.workers.guidance_tasks import run_guidance_reembed_task  # noqa: PLC0415
        run_guidance_reembed_task.delay(tenant_id, project_id, report_type)
        return {"dispatched": True}

    async def reembed(self, *, tenant_id: str | None = None, project_id: str | None = None,
                      report_type: str | None = None) -> dict:
        """Idempotent re-embed/backfill: embeds every chunk that has no
        embedding yet, or one stamped with a different model/dimensions than
        ``settings.guidance_embedding_model``/``guidance_embedding_dimensions``
        currently are. Never deletes or re-drafts a document/spec -- only
        updates each stale chunk's own embedding fields in place. Re-running
        with nothing stale is a no-op (reports checked=N, updated=0)."""
        stale = await self.chunks.list_stale_embeddings(
            model=settings.guidance_embedding_model, dimensions=settings.guidance_embedding_dimensions,
            tenant_id=tenant_id, project_id=project_id, report_type=report_type)
        result = {"checked": len(stale), "updated": 0, "failed": 0, "error": None}
        if not stale:
            return result
        if not settings.guidance_semantic_retrieval_enabled:
            result["error"] = "guidance_semantic_retrieval_enabled is false; backfill skipped"
            return result

        batch_size = max(1, settings.guidance_embedding_batch_size)
        for i in range(0, len(stale), batch_size):
            batch = stale[i:i + batch_size]
            try:
                vectors = await embed_texts([c["text"] for c in batch])
            except LLMError as exc:
                _log.warning("event=guidance_reembed_unavailable provider=%s error=%s",
                            settings.guidance_embedding_provider, exc)
                result["failed"] += len(batch)
                result["error"] = str(exc)
                continue
            for chunk, vector in zip(batch, vectors):
                await self.chunks.set_embedding(
                    chunk["_id"], vector, settings.guidance_embedding_model,
                    settings.guidance_embedding_dimensions)
                result["updated"] += 1
        _log.info("event=guidance_reembed_done checked=%d updated=%d failed=%d",
                  result["checked"], result["updated"], result["failed"])
        return result
