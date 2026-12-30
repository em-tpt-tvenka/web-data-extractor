from fastapi import APIRouter, Query
from fastapi.responses import FileResponse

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

@router.get("/{job_id}/sentiment")
async def get_job_sentiment(job_id: str) -> dict:
    """Progress of the LLM sentiment job for this scrape job (app/sentiment):
    status (pending | processing | completed | partially_completed | failed |
    skipped), counters and LLM usage. 404 until a sentiment job exists."""
    from app.core.exceptions import JobNotFoundError  # noqa: PLC0415
    from app.sentiment.repository import SentimentRepository  # noqa: PLC0415

    doc = await SentimentRepository().get_job(job_id)
    if doc is None:
        raise JobNotFoundError(f"no sentiment job for '{job_id}' (not enqueued yet, or the feature is off)")
    doc["job_id"] = doc.pop("_id")
    doc.pop("force", None)
    return doc  # FastAPI's encoder serialises the datetimes

@router.get("/{job_id}/exports/{key}")
async def download_export(job_id: str, key: str) -> FileResponse:
    """Download one of the job's own export files (key as in the job's
    `exports`, e.g. `json` / `excel`). 404 if the job, key or file is gone."""
    from app.orchestrator import export_files  # noqa: PLC0415

    path = export_files.find_export(await _manager.jobs.get(job_id), job_id, key)
    return FileResponse(path, filename=path.name)

@router.get("/{job_id}/exports/{key}/preview")
async def preview_export(job_id: str, key: str, rows: int = Query(default=50, ge=1, le=500)) -> dict:
    """First `rows` records of an export file: `type` is `json` (items),
    `table` (xlsx sheets: columns + rows), `text` or `unsupported`."""
    from starlette.concurrency import run_in_threadpool  # noqa: PLC0415

    from app.orchestrator import export_files  # noqa: PLC0415

    path = export_files.find_export(await _manager.jobs.get(job_id), job_id, key)
    return await run_in_threadpool(export_files.preview, path, rows)

@router.post("/{job_id}/cancel", response_model=JobStatusResponse)
async def cancel_job(job_id: str) -> JobStatusResponse:
    """Cooperative cancellation: a pending/queued job is marked cancelled
    immediately; a running job is flagged and stops at its next safe
    processing boundary, so the returned status may still be `running`
    briefly after this call -- poll GET /jobs/{job_id} to see it land."""
    return await _manager.cancel_job(job_id)
