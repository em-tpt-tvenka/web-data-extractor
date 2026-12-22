from __future__ import annotations

from app.core.config import settings
from app.orchestrator.recovery import age_minutes
from app.schemas.scraping import JobStatus
from app.storage.repositories.job_repository import JobRepository


async def jobs_health() -> dict:
    """Minimal operational visibility into the self-healing job pipeline
    (app.orchestrator.recovery) -- queue depth, how old the oldest queued job
    is, and how many jobs are currently past the timeout thresholds the
    recovery task acts on, without standing up Flower/Prometheus."""
    jobs = JobRepository()
    queued = await jobs.list_by_status({JobStatus.queued.value})
    running = await jobs.list_by_status({JobStatus.running.value})

    never_started = [d for d in queued if d.get("started_at") is None]
    oldest_queued_age = max(
        (a for a in (age_minutes(d.get("created_at")) for d in never_started) if a is not None),
        default=None,
    )
    stuck_queued = [
        d["job_id"] for d in never_started
        if (age_minutes(d.get("created_at")) or 0) >= settings.job_queued_timeout_minutes
    ]

    def _running_stale_age(d: dict) -> float | None:
        hb = age_minutes(d.get("last_heartbeat_at"))
        return hb if hb is not None else age_minutes(d.get("started_at"))

    stuck_running = [
        d["job_id"] for d in running
        if (_running_stale_age(d) or 0) >= settings.job_heartbeat_timeout_minutes
    ]

    total_recoveries = sum((d.get("recovery_count") or 0) for d in queued + running)

    return {
        "queued_count": len(queued),
        "running_count": len(running),
        "oldest_queued_age_minutes": round(oldest_queued_age, 1) if oldest_queued_age is not None else None,
        "stuck_queued_job_ids": stuck_queued,
        "stuck_running_job_ids": stuck_running,
        "total_recovery_attempts_in_flight": total_recoveries,
        "thresholds": {
            "job_queued_timeout_minutes": settings.job_queued_timeout_minutes,
            "job_heartbeat_timeout_minutes": settings.job_heartbeat_timeout_minutes,
            "job_max_recoveries": settings.job_max_recoveries,
        },
    }
