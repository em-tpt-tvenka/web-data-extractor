from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pymongo import ReturnDocument

from app.core.config import settings
from app.schemas.scraping import JobStatus
from app.storage import local_state
from app.storage.database import get_db

def _now() -> datetime:
    return datetime.now(timezone.utc)

# Only what JobManager._to_list_item reads: a job document also holds its full
# request, exports and progress state, which the list never shows.
_LIST_FIELDS = {
    "_id": 0,
    **dict.fromkeys(
        (
            "job_id", "platform", "status", "created_at", "started_at", "finished_at",
            "products_scraped", "records_written", "error", "execution_meta", "recovery_count",
            "request.search.product",
        ),
        1,
    ),
}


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
            # Self-healing bookkeeping (see app.orchestrator.recovery):
            # last_heartbeat_at is updated by IncrementalStore while a job is
            # running; execution_version is bumped each time the recovery
            # task redispatches an abandoned job, guarding the original
            # attempt's late final-status write via
            # mark_status_if_current_version; recovery_count bounds how many
            # times that can happen before the job is given up on.
            "last_heartbeat_at": None,
            "execution_version": 1,
            "recovery_count": 0,
            # Stamped by mark_status() every time status becomes `queued` --
            # app.orchestrator.recovery's "stuck_queued" check ages off this,
            # not created_at, so a job redispatched (or retried after a
            # resolved CAPTCHA/login challenge) long after its original
            # creation gets a fresh grace period instead of looking
            # immediately "stuck" again on the very next recovery pass.
            "last_queued_at": None,
            # Holds the current execution attempt's run_token while
            # try_claim_run()/release_run() guard against a duplicate
            # dispatch of this same job_id running concurrently (see
            # app.orchestrator.engine.Orchestrator.run_job).
            "running_token": None,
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
        fields = dict(extra)
        if status is JobStatus.queued:
            fields.setdefault("last_queued_at", _now())
        await self.update(job_id, status=status.value, **fields)

    async def heartbeat(self, job_id: str) -> None:
        """Liveness signal written periodically while a job is running (see
        IncrementalStore.product_scraped) -- the recovery task uses staleness
        of this field, not just status/started_at, to tell "still working"
        apart from "abandoned"."""
        await self.update(job_id, last_heartbeat_at=_now())

    async def bump_execution_version(self, job_id: str) -> int:
        """Called by the recovery task right before redispatching an
        abandoned job. Returns the new version. The original (abandoned)
        attempt's eventual `mark_status_if_current_version` call then becomes
        a no-op, so a stale worker finishing late can't clobber the
        redispatched attempt's result."""
        if not settings.use_mongodb:
            doc = local_state.job_get(job_id) or {}
            new_version = int(doc.get("execution_version") or 1) + 1
            local_state.job_update(job_id, {"execution_version": new_version})
            return new_version
        doc = await self._col.find_one_and_update(
            {"job_id": job_id}, {"$inc": {"execution_version": 1}},
            return_document=ReturnDocument.AFTER, projection={"execution_version": 1},
        )
        return (doc or {}).get("execution_version", 1)

    async def mark_status_if_current_version(
        self, job_id: str, expected_version: int, status: JobStatus, **extra: Any
    ) -> bool:
        """Like mark_status, but only applies while execution_version still
        equals ``expected_version`` -- guards the final/terminal write of one
        execution attempt against a concurrently-redispatched newer attempt.
        Returns whether the write was applied."""
        fields = {"status": status.value, **extra}
        if not settings.use_mongodb:
            return local_state.job_update_if_version(job_id, expected_version, fields)
        result = await self._col.update_one(
            {"job_id": job_id, "execution_version": expected_version}, {"$set": fields}
        )
        return result.matched_count > 0

    async def try_claim_run(self, job_id: str, run_token: str, stale_cutoff: datetime) -> bool:
        """Atomically claims this job for one execution attempt, keyed by a
        per-attempt ``run_token``, so a duplicate/redelivered task for the
        same job_id -- a Celery task redelivered after its worker died
        mid-run (task_acks_late + task_reject_on_worker_lost), or a
        recovery.py redispatch racing a still-alive original attempt -- is
        rejected instead of silently re-running the whole scrape+export
        pipeline a second time (see
        app.orchestrator.engine.Orchestrator.run_job). Succeeds immediately
        if nothing currently holds the claim; also succeeds (steals it) if
        the current claim's own liveness signal (last_heartbeat_at, falling
        back to started_at) is older than ``stale_cutoff`` -- the exact
        staleness definition app.orchestrator.recovery already uses to call a
        job abandoned, so a genuinely stuck job's claim can still be
        recovered. Returns whether this call's run_token now holds the
        claim."""
        if not settings.use_mongodb:
            return local_state.job_try_claim(job_id, run_token, stale_cutoff)
        result = await self._col.update_one(
            {
                "job_id": job_id,
                "$or": [
                    {"running_token": None},
                    {"running_token": {"$exists": False}},
                    {"last_heartbeat_at": {"$lt": stale_cutoff}},
                    {"last_heartbeat_at": None, "started_at": {"$lt": stale_cutoff}},
                    {"last_heartbeat_at": None, "started_at": None},
                ],
            },
            {"$set": {"running_token": run_token}},
        )
        return result.matched_count > 0

    async def release_run(self, job_id: str, run_token: str) -> None:
        """Releases this attempt's claim from try_claim_run() -- only if it
        still holds it, so an attempt whose claim was already stolen can't
        clear the attempt that stole it."""
        if not settings.use_mongodb:
            local_state.job_release_claim(job_id, run_token)
            return
        await self._col.update_one(
            {"job_id": job_id, "running_token": run_token}, {"$set": {"running_token": None}}
        )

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
            cursor = self._col.find({}, _LIST_FIELDS).sort("created_at", -1).limit(limit)
            return [doc async for doc in cursor]
        docs.sort(key=lambda d: d.get("created_at") or "", reverse=True)
        return docs[:limit]
