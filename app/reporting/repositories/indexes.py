"""Index definitions for the reporting collections, created idempotently."""

from __future__ import annotations

from pymongo import ASCENDING, DESCENDING

from app.core.logging import get_logger
from app.reporting.repositories import (
    REPORT_ARTIFACTS,
    REPORT_GUIDANCE_CHUNKS,
    REPORT_GUIDANCE_DOCUMENTS,
    REPORT_GUIDANCE_SPECS,
    REPORT_INSIGHTS,
    REPORT_MODULES,
    REPORT_REVIEW_SENTIMENTS,
    REPORT_SECTION_CONFIGS,
    REPORT_SECTIONS,
    REPORT_SUMMARIES,
    REPORTS,
)
from app.storage.database import get_db

_log = get_logger("reporting.indexes")

_INDEXES = {
    REPORT_SUMMARIES: [
        ([("summary_key", ASCENDING)], {"name": "summary_key"}),
        ([("tenant_id", ASCENDING), ("project_id", ASCENDING)], {"name": "tenant_project"}),
        ([("summary_type", ASCENDING)], {"name": "summary_type"}),
        ([("created_at", DESCENDING)], {"name": "created_at"}),
    ],
    REPORTS: [
        ([("_id", ASCENDING)], {"name": "_id_", "existing": True}),
        ([("tenant_id", ASCENDING), ("project_id", ASCENDING)], {"name": "tenant_project"}),
        ([("status", ASCENDING)], {"name": "status"}),
        ([("summary_id", ASCENDING)], {"name": "summary_id"}),
        ([("created_at", DESCENDING)], {"name": "created_at"}),
    ],
    REPORT_INSIGHTS: [
        ([("report_id", ASCENDING)], {"name": "report_id"}),
        ([("summary_id", ASCENDING)], {"name": "summary_id"}),
        ([("tenant_id", ASCENDING), ("project_id", ASCENDING)], {"name": "tenant_project"}),
        ([("section", ASCENDING)], {"name": "section"}),
    ],
    REPORT_ARTIFACTS: [
        ([("report_id", ASCENDING)], {"name": "report_id"}),
        ([("tenant_id", ASCENDING), ("project_id", ASCENDING)], {"name": "tenant_project"}),
    ],
    REPORT_REVIEW_SENTIMENTS: [
        ([("review_id", ASCENDING)], {"name": "review_id"}),
        ([("platform", ASCENDING), ("product_id", ASCENDING)], {"name": "platform_product"}),
        ([("brand", ASCENDING)], {"name": "brand"}),
        ([("tenant_id", ASCENDING), ("project_id", ASCENDING)], {"name": "tenant_project"}),
        ([("sentiment", ASCENDING)], {"name": "sentiment"}),
    ],
    # Catalog: _id is the module/section id itself, so an id can exist once.
    REPORT_MODULES: [
        ([("display_order", ASCENDING)], {"name": "display_order"}),
        ([("domain", ASCENDING), ("is_active", ASCENDING)], {"name": "domain_active"}),
    ],
    REPORT_SECTIONS: [
        ([("module_id", ASCENDING), ("display_order", ASCENDING)], {"name": "module_order"}),
        ([("handler", ASCENDING)], {"name": "handler"}),
        ([("is_active", ASCENDING)], {"name": "is_active"}),
    ],
    # A report holds each section at most once: enforced by the database,
    # not only by the service that adds sections.
    REPORT_SECTION_CONFIGS: [
        ([("report_id", ASCENDING), ("section_id", ASCENDING)],
         {"name": "report_section_unique", "unique": True}),
        ([("report_id", ASCENDING), ("display_order", ASCENDING)], {"name": "report_order"}),
        ([("section_id", ASCENDING)], {"name": "section_id"}),
        ([("module_id", ASCENDING)], {"name": "module_id"}),
    ],
    REPORT_GUIDANCE_DOCUMENTS: [
        ([("tenant_id", ASCENDING), ("project_id", ASCENDING), ("report_type", ASCENDING)],
         {"name": "scope"}),
        ([("content_hash", ASCENDING)], {"name": "content_hash"}),
        ([("status", ASCENDING)], {"name": "status"}),
    ],
    REPORT_GUIDANCE_SPECS: [
        ([("tenant_id", ASCENDING), ("project_id", ASCENDING), ("report_type", ASCENDING),
          ("status", ASCENDING)], {"name": "scope_status"}),
        ([("document_id", ASCENDING)], {"name": "document_id"}),
    ],
    REPORT_GUIDANCE_CHUNKS: [
        ([("tenant_id", ASCENDING), ("project_id", ASCENDING), ("report_type", ASCENDING)],
         {"name": "scope"}),
        ([("document_id", ASCENDING)], {"name": "document_id"}),
    ],
}

_done: set[int] = set()


async def ensure_reporting_indexes() -> None:
    db = get_db()
    key = id(db.client)
    if key in _done:
        return
    for collection, specs in _INDEXES.items():
        for keys, opts in specs:
            if opts.pop("existing", False):
                continue
            try:
                await db[collection].create_index(keys, **opts)
            except Exception as exc:  # pragma: no cover - index race/opts
                _log.warning("event=index_failed collection=%s error=%s", collection, exc)
    _done.add(key)
