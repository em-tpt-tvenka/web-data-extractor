from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.captcha.anomaly_repository import anomaly_repository as _anomalies
from app.core.exceptions import ChallengeNotFoundError
from app.captcha.human_handler import human_handler as _handler

router = APIRouter(prefix="/captcha", tags=["captcha"])


class ChallengeActionRequest(BaseModel):
    note: str | None = None


@router.get("/pending")
async def list_pending(job_id: str | None = Query(default=None)) -> list[dict]:
    return await _handler.list_pending(job_id=job_id)


# Anomaly routes are registered before the /{challenge_id} catch-all below,
# so "/captcha/anomalies" isn't swallowed as a challenge_id lookup.
@router.get("/anomalies")
async def list_anomalies(
    platform: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> list[dict]:
    events = await _anomalies.list(platform=platform, status=status)
    return [e.to_doc() for e in events]


@router.get("/anomalies/{event_id}")
async def get_anomaly(event_id: str) -> dict:
    event = await _anomalies.get(event_id)
    if event is None:
        raise ChallengeNotFoundError(f"anomaly event '{event_id}' not found")
    return event.to_doc()


@router.post("/anomalies/{event_id}/acknowledge")
async def acknowledge_anomaly(event_id: str) -> dict:
    event = await _anomalies.get(event_id)
    if event is None:
        raise ChallengeNotFoundError(f"anomaly event '{event_id}' not found")
    await _anomalies.set_status(event_id, "acknowledged")
    updated = await _anomalies.get(event_id)
    return updated.to_doc()


@router.get("/{challenge_id}")
async def get_challenge(challenge_id: str) -> dict:
    challenge = await _handler.get(challenge_id)
    return challenge.to_doc()


@router.post("/{challenge_id}/resolve")
async def resolve_challenge(challenge_id: str, body: ChallengeActionRequest | None = None) -> dict:
    challenge = await _handler.resolve(challenge_id, note=body.note if body else None)
    return challenge.to_doc()


@router.post("/{challenge_id}/fail")
async def fail_challenge(challenge_id: str, body: ChallengeActionRequest | None = None) -> dict:
    challenge = await _handler.fail(challenge_id, reason=body.note if body else None)
    return challenge.to_doc()
