from __future__ import annotations

from app.captcha.browser_controller import CaptchaBrowserController, browser_controller
from app.captcha.models import CaptchaChallenge, ChallengeState, utcnow
from app.captcha.state_repository import CaptchaStateRepository, state_repository
from app.core.exceptions import ChallengeNotFoundError
from app.core.logging import get_logger

_log = get_logger("captcha.human_handler")


class CaptchaHumanHandler:
    """Shared service both the CLI tool (``app.tools.captcha_review``) and the
    thin API router (``app.api.v1.captcha``) call. Never solves anything
    itself -- only records what a human operator reports, which
    CaptchaJobCoordinator's verification step then independently re-checks
    before trusting."""

    def __init__(
        self, repo: CaptchaStateRepository | None = None,
        browser: CaptchaBrowserController | None = None,
    ) -> None:
        self._repo = repo or state_repository
        self._browser = browser or browser_controller

    async def list_pending(self, *, job_id: str | None = None) -> list[dict]:
        challenges = await self._repo.pending(job_id=job_id)
        out = []
        for c in challenges:
            waiting_seconds = (utcnow() - c.detected_at).total_seconds() if c.detected_at else None
            out.append({
                **c.to_doc(),
                "waiting_seconds": waiting_seconds,
                "access": await self._browser.describe_access(c),
            })
        return out

    async def get(self, challenge_id: str) -> CaptchaChallenge:
        challenge = await self._repo.get(challenge_id)
        if challenge is None:
            raise ChallengeNotFoundError(f"captcha challenge '{challenge_id}' not found")
        return challenge

    async def resolve(self, challenge_id: str, *, note: str | None = None) -> CaptchaChallenge:
        """Operator reports the challenge is cleared. This does not itself
        mark RESOLVED -- it signals CaptchaJobCoordinator's poll loop to
        re-verify the live page before trusting it."""
        await self.get(challenge_id)
        await self._repo.update(challenge_id, resolution_method="operator_confirmed", notes=note)
        _log.info("event=captcha_operator_resolve challenge_id=%s", challenge_id)
        return await self.get(challenge_id)

    async def fail(self, challenge_id: str, *, reason: str | None = None) -> CaptchaChallenge:
        challenge = await self.get(challenge_id)
        await self._repo.set_state(challenge_id, ChallengeState.FAILED.value, resolved_at=utcnow(),
                                    notes=reason or "operator marked unresolved")
        # A challenge still being actively waited on (CaptchaJobCoordinator's
        # own _wait_loop) notices this via the challenge document itself and
        # stops on its own. But a job whose attempt already failed past that
        # point (e.g. a notify_only challenge -- the common case for a
        # headless worker) has nothing left polling this document at all, so
        # without this, "operator marked unresolved" here never reached the
        # job: it could still be auto-retried later (e.g. by a login/verify
        # flow resolving a *different*, stale pending challenge for the same
        # job_id) as if this one had never been marked failed.
        await self._request_job_cancel(challenge)
        _log.info("event=captcha_operator_fail challenge_id=%s reason=%s", challenge_id, reason)
        return await self.get(challenge_id)

    async def cancel(self, challenge_id: str, *, reason: str | None = None) -> CaptchaChallenge:
        challenge = await self.get(challenge_id)
        await self._repo.set_state(challenge_id, ChallengeState.CANCELLED.value, resolved_at=utcnow(),
                                    notes=reason or "cancelled by operator")
        await self._request_job_cancel(challenge)
        _log.info("event=captcha_operator_cancel challenge_id=%s reason=%s", challenge_id, reason)
        return await self.get(challenge_id)

    @staticmethod
    async def _request_job_cancel(challenge: CaptchaChallenge) -> None:
        if not challenge.job_id:
            return
        from app.orchestrator.cancellation import request_cancel
        await request_cancel(challenge.job_id)


human_handler = CaptchaHumanHandler()

__all__ = ["CaptchaHumanHandler", "ChallengeNotFoundError", "human_handler"]
