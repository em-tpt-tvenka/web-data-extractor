"""Persistence for the Report Guidance Knowledge Base: uploaded documents,
their drafted/approved specs, and retrieval chunks."""

from __future__ import annotations

from typing import Any

from app.reporting.repositories import (
    REPORT_GUIDANCE_CHUNKS,
    REPORT_GUIDANCE_DOCUMENTS,
    REPORT_GUIDANCE_SPECS,
)
from app.reporting.utils.report_helpers import now_iso
from app.storage.database import get_db


class GuidanceDocumentRepository:
    @property
    def _col(self):
        return get_db()[REPORT_GUIDANCE_DOCUMENTS]

    async def create(self, doc: dict) -> dict:
        now = now_iso()
        doc = {**doc, "created_at": now, "updated_at": now}
        await self._col.insert_one(doc)
        return doc

    async def get(self, document_id: str) -> dict | None:
        return await self._col.find_one({"_id": document_id})

    async def find_by_hash(self, tenant_id: str | None, project_id: str | None,
                           report_type: str, content_hash: str) -> dict | None:
        """Idempotent re-upload check: the same bytes, same scope, are never
        re-ingested -- the existing document is returned instead."""
        return await self._col.find_one({
            "tenant_id": tenant_id, "project_id": project_id,
            "report_type": report_type, "content_hash": content_hash,
        })

    async def list(self, *, tenant_id: str | None = None, project_id: str | None = None,
                   report_type: str | None = None) -> list[dict]:
        query: dict[str, Any] = {}
        if tenant_id is not None:
            query["tenant_id"] = tenant_id
        if project_id is not None:
            query["project_id"] = project_id
        if report_type is not None:
            query["report_type"] = report_type
        return [d async for d in self._col.find(query).sort("created_at", -1)]

    async def update(self, document_id: str, fields: dict) -> dict | None:
        if fields:
            await self._col.update_one(
                {"_id": document_id}, {"$set": {**fields, "updated_at": now_iso()}})
        return await self.get(document_id)

    async def delete(self, document_id: str) -> bool:
        res = await self._col.delete_one({"_id": document_id})
        return res.deleted_count == 1


class GuidanceSpecRepository:
    @property
    def _col(self):
        return get_db()[REPORT_GUIDANCE_SPECS]

    async def create(self, doc: dict) -> dict:
        now = now_iso()
        doc = {**doc, "created_at": now, "updated_at": now}
        await self._col.insert_one(doc)
        return doc

    async def get(self, spec_id: str) -> dict | None:
        return await self._col.find_one({"_id": spec_id})

    async def list(self, *, tenant_id: str | None = None, project_id: str | None = None,
                   report_type: str | None = None, status: str | None = None) -> list[dict]:
        query: dict[str, Any] = {}
        if tenant_id is not None:
            query["tenant_id"] = tenant_id
        if project_id is not None:
            query["project_id"] = project_id
        if report_type is not None:
            query["report_type"] = report_type
        if status is not None:
            query["status"] = status
        return [d async for d in self._col.find(query).sort("version", -1)]

    async def latest_version(self, tenant_id: str | None, project_id: str | None,
                             report_type: str) -> int:
        doc = await self._col.find_one(
            {"tenant_id": tenant_id, "project_id": project_id, "report_type": report_type},
            sort=[("version", -1)])
        return doc["version"] if doc else 0

    async def find_approved(self, tenant_id: str | None, project_id: str | None,
                            report_type: str) -> dict | None:
        """The single active spec for this scope: the highest-version
        ``approved`` one -- never more than one, enforced by ``approve``."""
        return await self._col.find_one(
            {"tenant_id": tenant_id, "project_id": project_id,
             "report_type": report_type, "status": "approved"},
            sort=[("version", -1)])

    async def approve(self, spec_id: str) -> dict | None:
        """Approve ``spec_id`` and deprecate every other spec in its scope,
        so exactly one approved spec ever exists per (report_type, tenant,
        project) -- the exact-match template resolution depends on this."""
        spec = await self.get(spec_id)
        if spec is None:
            return None
        await self._col.update_many(
            {"tenant_id": spec["tenant_id"], "project_id": spec["project_id"],
             "report_type": spec["report_type"], "status": "approved"},
            {"$set": {"status": "deprecated", "updated_at": now_iso()}},
        )
        now = now_iso()
        await self._col.update_one(
            {"_id": spec_id}, {"$set": {"status": "approved", "approved_at": now, "updated_at": now}})
        return await self.get(spec_id)

    async def update(self, spec_id: str, fields: dict) -> dict | None:
        if fields:
            await self._col.update_one(
                {"_id": spec_id}, {"$set": {**fields, "updated_at": now_iso()}})
        return await self.get(spec_id)


class GuidanceChunkRepository:
    @property
    def _col(self):
        return get_db()[REPORT_GUIDANCE_CHUNKS]

    async def insert_many(self, docs: list[dict]) -> None:
        if docs:
            await self._col.insert_many(docs)

    async def for_scope(self, tenant_id: str | None, project_id: str | None,
                        report_type: str) -> list[dict]:
        """Chunks pre-filtered to this scope -- similarity is scored only
        within this set, never across tenants/report types."""
        return [d async for d in self._col.find({
            "tenant_id": tenant_id, "project_id": project_id, "report_type": report_type,
        })]

    async def delete_for_document(self, document_id: str) -> int:
        res = await self._col.delete_many({"document_id": document_id})
        return res.deleted_count

    async def list_stale_embeddings(
        self, *, model: str, dimensions: int,
        tenant_id: str | None = None, project_id: str | None = None, report_type: str | None = None,
    ) -> list[dict]:
        """Chunks with no embedding, or one stamped with a different
        model/dimensions than currently configured -- the backfill candidate
        set. Never includes a chunk already current for ``model``/
        ``dimensions``, so a repeated backfill call is a no-op on them
        (idempotent)."""
        query: dict = {"$or": [
            {"embedding": None}, {"embedding_model": {"$ne": model}},
            {"embedding_dimensions": {"$ne": dimensions}},
        ]}
        if tenant_id is not None:
            query["tenant_id"] = tenant_id
        if project_id is not None:
            query["project_id"] = project_id
        if report_type is not None:
            query["report_type"] = report_type
        return [d async for d in self._col.find(query)]

    async def set_embedding(self, chunk_id: str, embedding: list[float], model: str, dimensions: int) -> None:
        await self._col.update_one(
            {"_id": chunk_id},
            {"$set": {"embedding": embedding, "embedding_model": model, "embedding_dimensions": dimensions}},
        )
