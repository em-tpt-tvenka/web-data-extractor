"""Periodic sweep that makes per-type expiration (app/core/config.py's
``captcha_ttl_overrides``) genuinely server-side rather than only
self-enforced by the one coroutine that's waiting on a challenge
(job_coordinator._wait_loop's own in-loop expiry branch). Without this, an
app/worker restart mid-wait would leave a challenge stuck in
WAITING_FOR_HUMAN forever, since the coroutine that would have raised
CaptchaUnresolvedError on its own deadline no longer exists.
"""

from __future__ import annotations

import asyncio

from app.captcha.event_repository import event_repository
from app.captcha.models import ChallengeState, InterventionEvent, InterventionEventType, utcnow
from app.captcha.state_repository import state_repository
from app.core import identifiers
from app.core.logging import get_logger
from app.workers.celery_app import celery_app

_log = get_logger("captcha.tasks")


async def expire_stale_interventions() -> dict:
    """Finds every non-terminal challenge whose ``wait_deadline_at`` has
    already passed and marks it TIMED_OUT. Safe to run concurrently with a
    live ``_wait_loop`` for the same challenge: whichever of the two sets the
    terminal state first "wins", and the other's ``set_state`` is a no-op in
    effect (the challenge is already terminal)."""
    expired = 0
    for challenge in await state_repository.pending():
        if challenge.wait_deadline_at is None or challenge.wait_deadline_at > utcnow():
            continue
        await state_repository.set_state(
            challenge.challenge_id, ChallengeState.TIMED_OUT.value, resolved_at=utcnow(),
            notes="expired by periodic sweep (no live wait loop observed the deadline)",
        )
        try:
            await event_repository.create(_timeout_event(challenge))
        except Exception:
            _log.exception("event=intervention_event_record_failed challenge_id=%s", challenge.challenge_id)
        expired += 1
        _log.warning("event=captcha_swept_expired challenge_id=%s job_id=%s platform=%s",
                     challenge.challenge_id, challenge.job_id, challenge.platform)
    return {"expired": expired}


def _timeout_event(challenge) -> InterventionEvent:
    return InterventionEvent(
        event_id=identifiers.intervention_event_id(), job_id=challenge.job_id,
        challenge_id=challenge.challenge_id, platform=challenge.platform,
        event_type=InterventionEventType.INTERVENTION_TIMED_OUT.value,
        details={"reason": "expired by periodic sweep"},
    )


@celery_app.task(name="captcha.expire_stale_interventions")
def expire_stale_interventions_task() -> dict:
    return asyncio.run(expire_stale_interventions())
