from __future__ import annotations

from app.platforms import challenge_resolution
from app.platforms.access_challenge import DetectionResult
from app.platforms.challenge_resolution import ResolutionResult


class CaptchaRecoveryEngine:
    """Thin wrapper around ``challenge_resolution.resolve()``'s existing,
    already-correct bounded-exponential-backoff branch for RATE_LIMITED/
    ACCESS_DENIED challenges. Not rewritten -- only ever invoked by
    CaptchaJobCoordinator for a detection the classifier already decided is
    eligible for RETRY_WITH_BACKOFF, so this never takes the CAPTCHA/
    wait-for-human branch of ``resolve()`` (headless=True, wait_for_clear=None
    forces that)."""

    async def attempt_backoff(
        self,
        detection: DetectionResult,
        *,
        attempt: int,
        max_retries: int,
        backoff_base_seconds: float = 5.0,
        backoff_cap_seconds: float = 120.0,
        platform: str = "",
        job_id: str = "",
    ) -> ResolutionResult:
        return await challenge_resolution.resolve(
            detection,
            attempt=attempt,
            max_retries=max_retries,
            backoff_base_seconds=backoff_base_seconds,
            backoff_cap_seconds=backoff_cap_seconds,
            headless=True,
            wait_for_clear=None,
            platform=platform,
            job_id=job_id,
        )


recovery_engine = CaptchaRecoveryEngine()

__all__ = ["CaptchaRecoveryEngine", "recovery_engine"]
