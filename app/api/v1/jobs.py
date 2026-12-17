from fastapi import APIRouter, Query

from app.orchestrator.job_manager import job_manager as _manager
from app.schemas.scraping import JobStatusResponse

router = APIRouter(prefix="/jobs", tags=["jobs"])

# Registered before the /{job_id} catch-all below, so "/jobs" (no id) isn't
# swallowed as a job_id lookup.
@router.get("")
async def list_jobs(limit: int = Query(default=100, ge=1, le=500)) -> list[dict]:
    """Server-side job history, most recently created first -- backed by the
    same store GET /jobs/{job_id} reads (local_data/jobs/ or MongoDB,
    depending on settings.use_mongodb). Replaces the old client-only
    (browser localStorage) job list."""
    return await _manager.list_jobs(limit)

@router.get("/{job_id}", response_model=JobStatusResponse)
async def get_job(job_id: str) -> JobStatusResponse:
    return await _manager.get_job(job_id)

@router.post("/{job_id}/cancel", response_model=JobStatusResponse)
async def cancel_job(job_id: str) -> JobStatusResponse:
    """Cooperative cancellation: a pending/queued job is marked cancelled
    immediately; a running job is flagged and stops at its next safe
    processing boundary, so the returned status may still be `running`
    briefly after this call -- poll GET /jobs/{job_id} to see it land."""
    return await _manager.cancel_job(job_id)
