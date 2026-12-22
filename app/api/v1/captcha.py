from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.captcha.anomaly_repository import anomaly_repository as _anomalies
from app.captcha.event_repository import event_repository as _events
from app.captcha.state_repository import state_repository as _state_repo
from app.core.exceptions import ChallengeNotFoundError
from app.captcha.human_handler import human_handler as _handler
from app.platforms.alibaba import login_flow as _alibaba_login
from app.platforms.amazon import login_flow as _amazon_login
from app.platforms.instagram import login_flow as _ig_login
from app.platforms.samsung import login_flow as _samsung_login
from app.platforms.twitter import login_flow as _twitter_login

router = APIRouter(prefix="/captcha", tags=["captcha"])


class ChallengeActionRequest(BaseModel):
    note: str | None = None


class AmazonLoginRequest(BaseModel):
    marketplace: str = "amazon.in"


@router.get("/pending")
async def list_pending(job_id: str | None = Query(default=None)) -> list[dict]:
    return await _handler.list_pending(job_id=job_id)


# Registered before the /{challenge_id} catch-all below, so "/captcha/history"
# isn't swallowed as a challenge_id lookup.
@router.get("/history")
async def list_history(limit: int = Query(default=200, ge=1, le=1000)) -> list[dict]:
    """Every challenge regardless of state (active + resolved/failed/timed
    out/cancelled), most recently detected first -- "/pending" stays the
    live/active-only list."""
    challenges = await _state_repo.list_all(limit=limit)
    return [c.to_doc() for c in challenges]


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


# Registered before the /{challenge_id} catch-all below, so "/captcha/instagram/login"
# isn't swallowed as a challenge_id lookup.
@router.get("/instagram/login/status")
async def instagram_login_status() -> dict:
    return _ig_login.status()


@router.post("/instagram/login")
async def instagram_login_start() -> dict:
    """Opens a real, visible Chrome window from this (host) process and waits
    for a human to log in to Instagram directly in it -- the only thing that
    can resolve a headless worker's AUTHENTICATION_REQUIRED challenge, since
    the worker container itself has no window to show. On success, every
    matching pending challenge is resolved and its job retried automatically."""
    return await _ig_login.start_interactive_login()


# Registered before the /{challenge_id} catch-all below, so "/captcha/amazon/login"
# isn't swallowed as a challenge_id lookup.
@router.get("/amazon/login/status")
async def amazon_login_status() -> dict:
    return _amazon_login.status()


@router.post("/amazon/login")
async def amazon_login_start(body: AmazonLoginRequest | None = None) -> dict:
    """Opens a real, visible Chrome window from this (host) process on the
    requested marketplace domain and waits for a human to sign in to Amazon
    directly in it -- the only thing that can resolve a headless worker's
    AUTHENTICATION_REQUIRED challenge (Amazon reduces/caps reviews shown to a
    signed-out visitor, so this also fires on a first-ever sign-in, not just
    an expired session). On success, every pending challenge whose job
    requested this same marketplace is resolved and retried automatically;
    a different marketplace's pending challenges are untouched."""
    marketplace = body.marketplace if body else "amazon.in"
    return await _amazon_login.start_interactive_login(marketplace=marketplace)


# Registered before the /{challenge_id} catch-all below, so
# "/captcha/alibaba/verify" isn't swallowed as a challenge_id lookup.
@router.get("/alibaba/verify/status")
async def alibaba_verify_status() -> dict:
    return _alibaba_login.status()


@router.post("/alibaba/verify")
async def alibaba_verify_start() -> dict:
    """Opens a real, visible Chrome window from this (host) process and waits
    for a human to clear Alibaba's slider/CAPTCHA directly in it -- the only
    thing that can resolve a headless worker's CAPTCHA_REQUIRED challenge,
    since the worker container itself has no window to show. On success,
    every matching pending challenge is resolved and its job retried
    automatically."""
    return await _alibaba_login.start_interactive_verification()


# Registered before the /{challenge_id} catch-all below, so
# "/captcha/samsung/verify" isn't swallowed as a challenge_id lookup.
@router.get("/samsung/verify/status")
async def samsung_verify_status() -> dict:
    return _samsung_login.status()


@router.post("/samsung/verify")
async def samsung_verify_start() -> dict:
    """Opens a real, visible Chrome window from this (host) process and waits
    for a human to clear Samsung's bot-check directly in it -- the only
    thing that can resolve a headless worker's CAPTCHA_REQUIRED challenge,
    since the worker container itself has no window to show. On success,
    every matching pending challenge is resolved and its job retried
    automatically."""
    return await _samsung_login.start_interactive_verification()


# Registered before the /{challenge_id} catch-all below, so
# "/captcha/twitter/login" isn't swallowed as a challenge_id lookup.
@router.get("/twitter/login/status")
async def twitter_login_status() -> dict:
    return _twitter_login.status()


@router.post("/twitter/login")
async def twitter_login_start() -> dict:
    """Opens a real, visible Chrome window from this (host) process and waits
    for a human to log in to the dummy Twitter/X account directly in it --
    the only thing that can resolve a headless worker's AUTHENTICATION_REQUIRED
    challenge, since the worker container itself has no window to show. On
    success, every matching pending challenge is resolved and its job retried
    automatically."""
    return await _twitter_login.start_interactive_login()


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


@router.post("/{challenge_id}/cancel")
async def cancel_challenge(challenge_id: str, body: ChallengeActionRequest | None = None) -> dict:
    """Cancels the *challenge* only -- cancelling the scraping job itself (if
    the operator wants to give up on the job entirely, not just this one
    wait) is a separate action via the existing jobs API."""
    challenge = await _handler.cancel(challenge_id, reason=body.note if body else None)
    return challenge.to_doc()


@router.get("/{challenge_id}/events")
async def list_challenge_events(challenge_id: str) -> list[dict]:
    events = await _events.for_challenge(challenge_id)
    return [e.to_doc() for e in events]
