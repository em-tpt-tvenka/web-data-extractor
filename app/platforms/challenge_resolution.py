from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum

from app.core.config import settings
from app.core.logging import get_logger
from app.platforms.access_challenge import AccessStatus, DetectionResult

_log = get_logger("platforms.challenge_resolution")


class RecoveryStrategy(str, Enum):
    CONTINUE = "continue"
    RETRY_WITH_BACKOFF = "retry_with_backoff"
    WAIT_FOR_MANUAL_CLEARANCE = "wait_for_manual_clearance"
    VERIFICATION_REQUIRED = "verification_required"
    STOP_PERMANENT = "stop_permanent"


@dataclass(frozen=True)
class ResolutionResult:
    strategy: RecoveryStrategy
    resolved: bool
    attempts: int
    duration_seconds: float
    reason: str = ""


async def resolve(
    detection: DetectionResult,
    *,
    attempt: int,
    max_retries: int,
    backoff_base_seconds: float = 5.0,
    backoff_cap_seconds: float = 120.0,
    headless: bool = True,
    wait_for_clear: Callable[[], Awaitable[bool]] | None = None,
    max_wait_seconds: float = settings.captcha_wait_seconds,
    poll_interval_seconds: float = 2.0,
    platform: str = "",
    job_id: str = "",
) -> ResolutionResult:
    """Decide and (where applicable) perform the recovery for one detected
    challenge. Never retries a non-NORMAL status forever: ``max_retries``
    bounds rate-limit/access-denied backoff, and a CAPTCHA with no visible
    browser to solve it is reported as VERIFICATION_REQUIRED immediately,
    never silently retried."""
    start = time.monotonic()

    if not detection.blocked:
        return ResolutionResult(RecoveryStrategy.CONTINUE, resolved=True,
                                 attempts=attempt, duration_seconds=0.0)

    _log.warning(
        "event=challenge_detected platform=%s job_id=%s status=%s reason=%s attempt=%d/%d",
        platform, job_id, detection.status.value, detection.reason, attempt, max_retries,
    )

    if detection.status is AccessStatus.CAPTCHA:
        if headless or wait_for_clear is None:
            return ResolutionResult(
                RecoveryStrategy.VERIFICATION_REQUIRED, resolved=False, attempts=attempt,
                duration_seconds=time.monotonic() - start,
                reason="headless; no visible browser to solve the challenge" if headless
                       else "no clearance check available",
            )
        _log.warning(
            "event=manual_action_required platform=%s job_id=%s "
            "message=ACTION REQUIRED: a CAPTCHA/verification challenge is showing in the visible "
            "browser window -- please solve it manually. Waiting up to %.0fs.",
            platform, job_id, max_wait_seconds,
        )
        deadline = time.monotonic() + max_wait_seconds
        while time.monotonic() < deadline:
            await asyncio.sleep(poll_interval_seconds)
            try:
                if await wait_for_clear():
                    return ResolutionResult(
                        RecoveryStrategy.WAIT_FOR_MANUAL_CLEARANCE, resolved=True,
                        attempts=attempt, duration_seconds=time.monotonic() - start,
                    )
            except Exception as exc:
                _log.warning("event=clearance_check_failed platform=%s error=%s", platform, exc)
        return ResolutionResult(
            RecoveryStrategy.VERIFICATION_REQUIRED, resolved=False, attempts=attempt,
            duration_seconds=time.monotonic() - start, reason="not cleared in time",
        )

    # RATE_LIMITED / ACCESS_DENIED: bounded retry with exponential backoff --
    # never retried indefinitely (see max_retries).
    if attempt > max_retries:
        return ResolutionResult(
            RecoveryStrategy.STOP_PERMANENT, resolved=False, attempts=attempt,
            duration_seconds=time.monotonic() - start,
            reason=f"exhausted {max_retries} retries",
        )
    wait = min(backoff_cap_seconds, backoff_base_seconds * (2 ** (attempt - 1)))
    wait += random.uniform(0, wait / 3)
    _log.info("event=recovery_backoff platform=%s job_id=%s status=%s wait=%.0fs attempt=%d/%d",
               platform, job_id, detection.status.value, wait, attempt, max_retries)
    await asyncio.sleep(wait)
    return ResolutionResult(
        RecoveryStrategy.RETRY_WITH_BACKOFF, resolved=False, attempts=attempt,
        duration_seconds=time.monotonic() - start,
    )
