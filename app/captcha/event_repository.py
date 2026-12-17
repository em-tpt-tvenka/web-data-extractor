from __future__ import annotations

from app.captcha import INTERVENTION_EVENTS
from app.captcha.models import InterventionEvent
from app.core.config import settings
from app.storage import local_state
from app.storage.database import get_db


class InterventionEventRepository:
    """Mongo-or-local-file repository for InterventionEvent documents,
    mirroring AnomalyRepository's convention. Append-only: events are never
    updated or deleted, only listed -- the full lifecycle history for a
    challenge survives even after the active CaptchaChallenge document moves
    on to a new state."""

    @property
    def _col(self):
        return get_db()[INTERVENTION_EVENTS]

    async def ensure_indexes(self) -> None:
        if not settings.use_mongodb:
            return
        await self._col.create_index("event_id", unique=True)
        await self._col.create_index([("job_id", 1), ("created_at", -1)])
        await self._col.create_index([("challenge_id", 1), ("created_at", -1)])

    async def create(self, event: InterventionEvent) -> None:
        doc = event.to_doc()
        if not settings.use_mongodb:
            local_state.intervention_event_put(doc)
            return
        await self._col.insert_one(doc)

    async def for_job(self, job_id: str) -> list[InterventionEvent]:
        if not settings.use_mongodb:
            docs = local_state.intervention_event_list(job_id=job_id)
            docs.sort(key=lambda d: d.get("created_at") or "")
        else:
            docs = await self._col.find({"job_id": job_id}, {"_id": 0}) \
                .sort("created_at", 1).to_list(length=None)
        return [InterventionEvent.from_doc(d) for d in docs]

    async def for_challenge(self, challenge_id: str) -> list[InterventionEvent]:
        if not settings.use_mongodb:
            docs = local_state.intervention_event_list(challenge_id=challenge_id)
            docs.sort(key=lambda d: d.get("created_at") or "")
        else:
            docs = await self._col.find({"challenge_id": challenge_id}, {"_id": 0}) \
                .sort("created_at", 1).to_list(length=None)
        return [InterventionEvent.from_doc(d) for d in docs]


event_repository = InterventionEventRepository()

__all__ = ["InterventionEventRepository", "event_repository"]
