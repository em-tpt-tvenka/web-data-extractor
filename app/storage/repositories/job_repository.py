from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.core.config import settings
from app.schemas.scraping import JobStatus
from app.storage import local_state
from app.storage.database import get_db

def _now() -> datetime:
    return datetime.now(timezone.utc)

class JobRepository:
    @property
    def _col(self):
        return get_db().jobs

    async def create(self, job_id: str, platform: str, request: dict) -> dict:
        doc = {
            "job_id": job_id,
            "platform": platform,
            "status": JobStatus.pending.value,
            "request": request,
            "created_at": _now(),
            "started_at": None,
            "finished_at": None,
            "products_scraped": 0,
            "records_written": 0,
            "quality": None,
            "exports": None,
            "execution_meta": None,
            "error": None,
        }
        if not settings.use_mongodb:
            local_state.job_put(doc)
            return doc
        await self._col.insert_one(doc)
        return doc

    async def get(self, job_id: str) -> dict | None:
        if not settings.use_mongodb:
            return local_state.job_get(job_id)
        return await self._col.find_one({"job_id": job_id}, {"_id": 0})

    async def update(self, job_id: str, **fields: Any) -> None:
        if fields and not settings.use_mongodb:
            local_state.job_update(job_id, fields)
        elif fields:
            await self._col.update_one({"job_id": job_id}, {"$set": fields})

    async def mark_status(self, job_id: str, status: JobStatus, **extra: Any) -> None:
        await self.update(job_id, status=status.value, **extra)

    async def list_by_status(self, statuses: set[str]) -> list[dict]:
        if not settings.use_mongodb:
            return local_state.job_list(statuses=statuses)
        return [doc async for doc in self._col.find({"status": {"$in": list(statuses)}}, {"_id": 0})]

    async def list_all(self, limit: int = 200) -> list[dict]:
        """Every job regardless of status, most recently created first --
        server-side history backed by whichever store is active (local_data/
        jobs/*.json or MongoDB), not a client-only list."""
        if not settings.use_mongodb:
            docs = local_state.job_list()
        else:
            docs = [doc async for doc in self._col.find({}, {"_id": 0})]
        docs.sort(key=lambda d: d.get("created_at") or "", reverse=True)
        return docs[:limit]
