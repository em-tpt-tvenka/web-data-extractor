from fastapi import APIRouter

from app.orchestrator.job_manager import job_manager as _manager
from app.schemas.scraping import JobStatusResponse

router = APIRouter(prefix="/jobs", tags=["jobs"])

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
