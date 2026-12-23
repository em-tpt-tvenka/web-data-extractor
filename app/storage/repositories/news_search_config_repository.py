"""Scheduled News Monitoring configs (``news_search_configurations``):
DB-driven recurring Google News extraction, replacing
``settings.google_news_tracked_brands`` as the user-facing scheduling path.
A config is created once (via POST /api/v1/news/configs) and Celery beat
polls for due configs instead of a second, parallel scheduling system --
same pattern ``jobs.recover_stuck_jobs`` already uses for the job lifecycle."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.core import identifiers
from app.storage.database import get_db

COLLECTION = "news_search_configurations"

_FREQUENCY_DELTAS = {
    "6h": timedelta(hours=6),
    "daily": timedelta(days=1),
    "weekly": timedelta(days=7),
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def next_run_after(frequency: str, *, base: datetime | None = None) -> datetime | None:
    """``None`` for "once" -- a one-shot config has no next run."""
    delta = _FREQUENCY_DELTAS.get(frequency)
    if delta is None:
        return None
    return (base or _now()) + delta


class NewsSearchConfigRepository:
    @property
    def _col(self):
        return get_db()[COLLECTION]

    async def create(
        self, *, tenant_id: str | None, project_id: str | None, name: str,
        search: dict[str, Any], options: dict[str, Any], frequency: str,
    ) -> dict:
        now = _now()
        run_now = frequency == "once"
        doc = {
            "_id": identifiers.news_config_id(),
            "tenant_id": tenant_id,
            "project_id": project_id,
            "name": name,
            "search": search,
            "options": options,
            "frequency": frequency,  # once | 6h | daily | weekly
            "status": "active",
            # A "once" config is due immediately; the scheduler flips it to
            # "completed" after its single run.
            "next_run_at": now if run_now else next_run_after(frequency, base=now),
            "last_run_at": None,
            "last_job_id": None,
            "last_job_status": None,
            "created_at": now,
            "updated_at": now,
        }
        await self._col.insert_one(doc)
        return doc

    async def get(self, config_id: str) -> dict | None:
        return await self._col.find_one({"_id": config_id})

    async def list(self, *, tenant_id: str | None = None, project_id: str | None = None) -> list[dict]:
        q: dict[str, Any] = {}
        if tenant_id is not None:
            q["tenant_id"] = tenant_id
        if project_id is not None:
            q["project_id"] = project_id
        return [d async for d in self._col.find(q).sort("created_at", -1)]

    async def set_status(self, config_id: str, status: str) -> bool:
        res = await self._col.update_one(
            {"_id": config_id}, {"$set": {"status": status, "updated_at": _now()}},
        )
        return res.matched_count > 0

    async def delete(self, config_id: str) -> bool:
        res = await self._col.delete_one({"_id": config_id})
        return res.deleted_count > 0

    async def due_configs(self, *, limit: int = 100) -> list[dict]:
        """Active configs whose ``next_run_at`` has arrived. Whether the
        previous job is still running is checked separately against the
        live job status (``last_job_status`` here is a display cache, not
        trustworthy enough to filter on -- it is only updated when we
        dispatch, never when the job later finishes on its own)."""
        now = _now()
        cursor = self._col.find({
            "status": "active", "next_run_at": {"$lte": now},
        }).limit(limit)
        return [d async for d in cursor]

    async def mark_dispatched(self, config_id: str, *, job_id: str) -> None:
        await self._col.update_one(
            {"_id": config_id},
            {"$set": {"last_job_id": job_id, "last_job_status": "queued",
                      "last_run_at": _now(), "updated_at": _now()}},
        )

    async def advance_schedule(self, config_id: str, *, frequency: str) -> None:
        now = _now()
        update: dict[str, Any] = {"updated_at": now}
        if frequency == "once":
            update["status"] = "completed"
            update["next_run_at"] = None
        else:
            update["next_run_at"] = next_run_after(frequency, base=now)
        await self._col.update_one({"_id": config_id}, {"$set": update})

    async def sync_job_status(self, config_id: str, *, status: str) -> None:
        await self._col.update_one(
            {"_id": config_id}, {"$set": {"last_job_status": status, "updated_at": _now()}},
        )

    async def ensure_indexes(self) -> None:
        await self._col.create_index("tenant_id")
        await self._col.create_index([("status", 1), ("next_run_at", 1)])
