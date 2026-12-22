from fastapi import APIRouter

from app.ops.jobs_health import jobs_health

router = APIRouter(prefix="/ops", tags=["ops"])


@router.get("/jobs-health")
async def get_jobs_health() -> dict:
    """Minimal operational visibility into the self-healing job pipeline --
    queue depth, oldest queued job's age, and which jobs are currently past
    the recovery task's timeout thresholds. Not a replacement for
    Flower/Prometheus, just enough to see what app.orchestrator.recovery is
    about to act on from a single request."""
    return await jobs_health()
