from typing import Annotated, Any

from fastapi import APIRouter, Body, status
from pydantic import ValidationError

from app.core.exceptions import PlatformNotImplementedError, RequestValidationError
from app.orchestrator.job_manager import JobManager
from app.schemas.scraping import JobCreatedResponse
from app.schemas.social import (
    IMPLEMENTED_SOCIAL_PLATFORMS,
    SOCIAL_REQUEST_EXAMPLE,
    SOCIAL_REQUEST_TEMPLATE,
    SocialScrapeRequest,
)

router = APIRouter(prefix="/social", tags=["social media"])
_manager = JobManager()

_EXAMPLES = {
    "instagram_vivo": {
        "summary": "Instagram: Vivo smartphones (all content types, CSV + JSON, no MongoDB)",
        "value": SOCIAL_REQUEST_EXAMPLE,
    },
    "minimal": {
        "summary": "Minimal: only the required fields, everything else defaults",
        "value": {"platform": "instagram", "search": {"product": "Samsung Galaxy S25", "brand": "Samsung"}},
    },
}


@router.post("/jobs", response_model=JobCreatedResponse, status_code=status.HTTP_202_ACCEPTED)
async def create_social_job(
    request: Annotated[SocialScrapeRequest, Body(openapi_examples=_EXAMPLES)],
) -> JobCreatedResponse:
    """Queue a social-media scraping job. Poll ``GET /api/v1/jobs/{job_id}``
    for status; results are written to local_data/exports/<platform>/."""
    if request.platform not in IMPLEMENTED_SOCIAL_PLATFORMS:
        raise PlatformNotImplementedError(
            f"'{request.platform}' is a recognised social platform but its scraper is not "
            f"implemented yet; available now: {sorted(IMPLEMENTED_SOCIAL_PLATFORMS)}"
        )
    try:
        scrape_request = request.to_scrape_request()
    except ValidationError as exc:
        raise RequestValidationError(f"invalid social request: {exc.errors()}")
    return await _manager.create_job(scrape_request)


@router.get("/request-template")
async def social_request_template() -> dict[str, Any]:
    """The blank request body (empty values = defaults)."""
    return SOCIAL_REQUEST_TEMPLATE
