"""Persistence for the report configuration catalog: ``report_modules``,
``report_sections`` and the per-report ``report_section_configs``.

Module and section documents use their own id as ``_id`` (and repeat it as
``module_id`` / ``section_id``), so the database itself refuses a duplicate
id. A report-section document's ``_id`` is ``"<report_id>:<section_id>"``
and a unique ``(report_id, section_id)`` index backs it, so a section can be
attached to a report only once, whichever code path tries.
"""

from __future__ import annotations

from typing import Any

from pymongo import ASCENDING
from pymongo.errors import DuplicateKeyError

from app.reporting.repositories import (
    REPORT_MODULES,
    REPORT_SECTION_CONFIGS,
    REPORT_SECTIONS,
)
from app.reporting.utils.report_helpers import now_iso
from app.storage.database import get_db

_ORDER = [("display_order", ASCENDING), ("_id", ASCENDING)]


def report_section_key(report_id: str, section_id: str) -> str:
    return f"{report_id}:{section_id}"


class ModuleRepository:
    @property
    def _col(self):
        return get_db()[REPORT_MODULES]

    async def list(self, *, active_only: bool = False, domain: str | None = None) -> list[dict]:
        query: dict[str, Any] = {}
        if active_only:
            query["is_active"] = True
        if domain:
            query["domain"] = domain
        return [d async for d in self._col.find(query).sort(_ORDER)]

    async def get(self, module_id: str) -> dict | None:
        return await self._col.find_one({"_id": module_id})

    async def create(self, doc: dict) -> bool:
        """Insert; False when the module id already exists."""
        now = now_iso()
        doc = {**doc, "_id": doc["module_id"], "created_at": now, "updated_at": now}
        try:
            await self._col.insert_one(doc)
        except DuplicateKeyError:
            return False
        return True

    async def update(self, module_id: str, fields: dict) -> dict | None:
        if fields:
            await self._col.update_one(
                {"_id": module_id}, {"$set": {**fields, "updated_at": now_iso()}})
        return await self.get(module_id)

    async def delete(self, module_id: str) -> bool:
        res = await self._col.delete_one({"_id": module_id})
        return res.deleted_count == 1

    async def seed(self, doc: dict) -> bool:
        """Insert only when missing (migration): never overwrites a record an
        operator may have edited since. True when it was inserted."""
        now = now_iso()
        res = await self._col.update_one(
            {"_id": doc["module_id"]},
            {"$setOnInsert": {**doc, "_id": doc["module_id"], "created_at": now, "updated_at": now}},
            upsert=True,
        )
        return res.upserted_id is not None


class SectionRepository:
    @property
    def _col(self):
        return get_db()[REPORT_SECTIONS]

    async def list(
        self,
        *,
        active_only: bool = False,
        module_ids: list[str] | None = None,
        section_ids: list[str] | None = None,
    ) -> list[dict]:
        query: dict[str, Any] = {}
        if active_only:
            query["is_active"] = True
        if module_ids is not None:
            query["module_id"] = {"$in": module_ids}
        if section_ids is not None:
            query["_id"] = {"$in": section_ids}
        return [d async for d in self._col.find(query).sort(_ORDER)]

    async def get(self, section_id: str) -> dict | None:
        return await self._col.find_one({"_id": section_id})

    async def count_for_module(self, module_id: str) -> int:
        return await self._col.count_documents({"module_id": module_id})

    async def create(self, doc: dict) -> bool:
        now = now_iso()
        doc = {**doc, "_id": doc["section_id"], "created_at": now, "updated_at": now}
        try:
            await self._col.insert_one(doc)
        except DuplicateKeyError:
            return False
        return True

    async def update(self, section_id: str, fields: dict) -> dict | None:
        if fields:
            await self._col.update_one(
                {"_id": section_id}, {"$set": {**fields, "updated_at": now_iso()}})
        return await self.get(section_id)

    async def delete(self, section_id: str) -> bool:
        res = await self._col.delete_one({"_id": section_id})
        return res.deleted_count == 1

    async def seed(self, doc: dict) -> bool:
        now = now_iso()
        res = await self._col.update_one(
            {"_id": doc["section_id"]},
            {"$setOnInsert": {**doc, "_id": doc["section_id"], "created_at": now, "updated_at": now}},
            upsert=True,
        )
        return res.upserted_id is not None


class ReportSectionRepository:
    @property
    def _col(self):
        return get_db()[REPORT_SECTION_CONFIGS]

    async def for_report(self, report_id: str) -> list[dict]:
        return [d async for d in self._col.find({"report_id": report_id}).sort(_ORDER)]

    async def section_ids(self, report_id: str) -> list[str]:
        return [d["section_id"] for d in await self.for_report(report_id)]

    async def count_for_section(self, section_id: str) -> int:
        return await self._col.count_documents({"section_id": section_id})

    async def count_for_module(self, module_id: str) -> int:
        return await self._col.count_documents({"module_id": module_id})

    async def add(self, report_id: str, section: dict, display_order: int,
                  settings: dict | None = None) -> bool:
        """Attach a section to a report. False when the report already has
        it (the unique index decides, so concurrent adds cannot duplicate)."""
        now = now_iso()
        doc = {
            "_id": report_section_key(report_id, section["_id"]),
            "report_id": report_id,
            "section_id": section["_id"],
            "module_id": section.get("module_id"),
            "display_order": display_order,
            "settings": settings or {},
            "created_at": now,
            "updated_at": now,
        }
        try:
            await self._col.insert_one(doc)
        except DuplicateKeyError:
            return False
        return True

    async def seed(self, report_id: str, section_id: str, module_id: str | None,
                   display_order: int) -> bool:
        """Insert-if-missing for the migration backfill of existing reports."""
        now = now_iso()
        res = await self._col.update_one(
            {"_id": report_section_key(report_id, section_id)},
            {"$setOnInsert": {
                "report_id": report_id, "section_id": section_id, "module_id": module_id,
                "display_order": display_order, "settings": {},
                "created_at": now, "updated_at": now,
            }},
            upsert=True,
        )
        return res.upserted_id is not None

    async def update(self, report_id: str, section_id: str, fields: dict) -> dict | None:
        key = report_section_key(report_id, section_id)
        if fields:
            await self._col.update_one({"_id": key}, {"$set": {**fields, "updated_at": now_iso()}})
        return await self._col.find_one({"_id": key})

    async def remove(self, report_id: str, section_id: str) -> bool:
        res = await self._col.delete_one({"_id": report_section_key(report_id, section_id)})
        return res.deleted_count == 1
