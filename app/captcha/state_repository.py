from __future__ import annotations

from app.captcha import CAPTCHA_CHALLENGES
from app.captcha.models import CaptchaChallenge, NON_TERMINAL_STATES
from app.core.config import settings
from app.storage import local_state
from app.storage.database import get_db


class CaptchaStateRepository:
    """Mongo-or-local-file repository for CaptchaChallenge documents, mirroring
    JobRepository's ``_col`` + ``local_state`` fallback convention so the
    CAPTCHA system works identically whether ``settings.use_mongodb`` is on
    or off."""

    @property
    def _col(self):
        return get_db()[CAPTCHA_CHALLENGES]

    async def ensure_indexes(self) -> None:
        if not settings.use_mongodb:
            return
        await self._col.create_index("challenge_id", unique=True)
        await self._col.create_index([("job_id", 1)])
        await self._col.create_index([("platform", 1), ("state", 1)])

    async def create(self, challenge: CaptchaChallenge) -> None:
        doc = challenge.to_doc()
        if not settings.use_mongodb:
            local_state.captcha_put(doc)
            return
        await self._col.insert_one(doc)

    async def get(self, challenge_id: str) -> CaptchaChallenge | None:
        if not settings.use_mongodb:
            doc = local_state.captcha_get(challenge_id)
        else:
            doc = await self._col.find_one({"challenge_id": challenge_id}, {"_id": 0})
        return CaptchaChallenge.from_doc(doc) if doc else None

    async def update(self, challenge_id: str, **fields) -> None:
        if not settings.use_mongodb:
            local_state.captcha_update(challenge_id, fields)
            return
        await self._col.update_one({"challenge_id": challenge_id}, {"$set": fields})

    async def set_state(self, challenge_id: str, state: str, **extra) -> None:
        await self.update(challenge_id, state=state, **extra)

    async def pending(self, *, job_id: str | None = None) -> list[CaptchaChallenge]:
        """Challenges an operator could still act on (non-terminal state)."""
        states = {s.value for s in NON_TERMINAL_STATES}
        if not settings.use_mongodb:
            docs = local_state.captcha_list(job_id=job_id, states=states)
        else:
            query: dict = {"state": {"$in": sorted(states)}}
            if job_id is not None:
                query["job_id"] = job_id
            docs = await self._col.find(query, {"_id": 0}).to_list(length=1000)
        return [CaptchaChallenge.from_doc(d) for d in docs]

    async def for_job(self, job_id: str) -> list[CaptchaChallenge]:
        """ALL challenges for a job, regardless of state (unlike ``pending``,
        which filters to non-terminal only). Used after a scrape returns
        without raising, to check whether it quietly stopped early on an
        unresolved block rather than finishing cleanly."""
        if not settings.use_mongodb:
            docs = local_state.captcha_list(job_id=job_id)
        else:
            docs = await self._col.find({"job_id": job_id}, {"_id": 0}).to_list(length=1000)
        return [CaptchaChallenge.from_doc(d) for d in docs]

    async def list_all(self, *, limit: int = 200) -> list[CaptchaChallenge]:
        """Every challenge regardless of state, most recently detected first --
        the cross-job history view (active + resolved/failed/timed out/
        cancelled), unlike ``pending`` which filters to non-terminal only."""
        if not settings.use_mongodb:
            docs = local_state.captcha_list()
            docs.sort(key=lambda d: d.get("detected_at") or "", reverse=True)
            docs = docs[:limit]
        else:
            docs = await self._col.find({}, {"_id": 0}) \
                .sort("detected_at", -1).to_list(length=limit)
        return [CaptchaChallenge.from_doc(d) for d in docs]


state_repository = CaptchaStateRepository()

__all__ = ["CaptchaStateRepository", "state_repository"]
