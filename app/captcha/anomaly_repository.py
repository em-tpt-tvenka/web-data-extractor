from __future__ import annotations

from typing import Any

from app.captcha import ANOMALY_EVENTS, PLATFORM_BASELINES
from app.captcha.models import AnomalyEvent
from app.core.config import settings
from app.storage import local_state
from app.storage.database import get_db


class AnomalyRepository:
    """Mongo-or-local-file repository for AnomalyEvent documents, mirroring
    CaptchaStateRepository's convention so Layer 2/3 monitoring works
    identically whether ``settings.use_mongodb`` is on or off."""

    @property
    def _col(self):
        return get_db()[ANOMALY_EVENTS]

    async def ensure_indexes(self) -> None:
        if not settings.use_mongodb:
            return
        await self._col.create_index("event_id", unique=True)
        await self._col.create_index([("platform", 1), ("created_at", -1)])
        await self._col.create_index([("job_id", 1)])

    async def create(self, event: AnomalyEvent) -> None:
        doc = event.to_doc()
        if not settings.use_mongodb:
            local_state.anomaly_put(doc)
            return
        await self._col.insert_one(doc)

    async def get(self, event_id: str) -> AnomalyEvent | None:
        if not settings.use_mongodb:
            docs = [d for d in local_state.anomaly_list() if d.get("event_id") == event_id]
            doc = docs[0] if docs else None
        else:
            doc = await self._col.find_one({"event_id": event_id}, {"_id": 0})
        return AnomalyEvent.from_doc(doc) if doc else None

    async def set_status(self, event_id: str, status: str) -> None:
        if not settings.use_mongodb:
            local_state.anomaly_update(event_id, {"status": status})
            return
        await self._col.update_one({"event_id": event_id}, {"$set": {"status": status}})

    async def list(self, *, platform: str | None = None, status: str | None = None,
                   limit: int = 200) -> list[AnomalyEvent]:
        if not settings.use_mongodb:
            docs = local_state.anomaly_list(platform=platform, status=status)
            docs.sort(key=lambda d: d.get("created_at") or "", reverse=True)
            docs = docs[:limit]
        else:
            query: dict = {}
            if platform is not None:
                query["platform"] = platform
            if status is not None:
                query["status"] = status
            docs = await self._col.find(query, {"_id": 0}).sort("created_at", -1).to_list(length=limit)
        return [AnomalyEvent.from_doc(d) for d in docs]


class PlatformBaselineRepository:
    """Tiny per-platform rolling-state store (recent product counts,
    consecutive empty/failure streaks, response-time samples) that
    AnomalyMonitor needs to tell "this platform usually returns nothing for
    this kind of search" apart from "this platform usually returns plenty and
    just returned nothing". Deliberately not a full time-series store --
    one small doc per platform, same Mongo-or-local-file convention."""

    @property
    def _col(self):
        return get_db()[PLATFORM_BASELINES]

    async def ensure_indexes(self) -> None:
        if not settings.use_mongodb:
            return
        await self._col.create_index("platform", unique=True)

    async def get(self, platform: str) -> dict[str, Any]:
        if not settings.use_mongodb:
            doc = local_state.baseline_get(platform)
        else:
            doc = await self._col.find_one({"platform": platform}, {"_id": 0})
        return doc or {
            "platform": platform,
            "recent_product_counts": [],
            "consecutive_empty_results": 0,
            "consecutive_failures": 0,
            "response_time_samples": [],
        }

    async def put(self, platform: str, doc: dict[str, Any]) -> None:
        doc = {**doc, "platform": platform}
        if not settings.use_mongodb:
            local_state.baseline_put(platform, doc)
            return
        await self._col.update_one({"platform": platform}, {"$set": doc}, upsert=True)


anomaly_repository = AnomalyRepository()
baseline_repository = PlatformBaselineRepository()

__all__ = [
    "AnomalyRepository", "PlatformBaselineRepository",
    "anomaly_repository", "baseline_repository",
]
