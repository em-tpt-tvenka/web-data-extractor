from __future__ import annotations

import asyncio

from pymongo.errors import DuplicateKeyError

from app.core import identifiers
from app.core.config import settings
from app.storage import local_state
from app.storage.database import get_db

_CONTEXT_ID = "default"

# This single-tenant app's tenant_id/project_id never change without a
# restart, so the context is cached at module scope once resolved instead of
# re-querying Mongo on every batch flush. The lock only guards the first,
# cache-miss resolution so concurrent jobs starting at once don't race it.
_cached_context: dict | None = None
_cache_lock = asyncio.Lock()

class ProvisioningRepository:
    @property
    def _col(self):
        return get_db().provisioning

    async def get_or_create_context(self) -> dict:
        if not settings.use_mongodb:
            # Local-only mode: the file is the cache (not memoised here, so a
            # changed jobs_dir is honoured).
            return local_state.provisioning_context(lambda: {
                "_id": _CONTEXT_ID,
                "tenant_id": identifiers.tenant_id(),
                "project_id": identifiers.project_id(),
            })
        global _cached_context
        if _cached_context is not None:
            return _cached_context
        async with _cache_lock:
            if _cached_context is not None:  # resolved by another caller while we waited
                return _cached_context
            _cached_context = await self._resolve_context()
            return _cached_context

    async def _resolve_context(self) -> dict:
        existing = await self._col.find_one({"_id": _CONTEXT_ID})
        if existing:
            return existing

        doc = {
            "_id": _CONTEXT_ID,
            "tenant_id": identifiers.tenant_id(),
            "project_id": identifiers.project_id(),
        }
        try:
            await self._col.insert_one(doc)
            return doc
        except DuplicateKeyError:
            return await self._col.find_one({"_id": _CONTEXT_ID})
