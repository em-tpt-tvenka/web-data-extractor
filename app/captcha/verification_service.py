from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from app.core.config import settings
from app.core.logging import get_logger

_log = get_logger("captcha.verification")


class CaptchaVerificationService:
    """Re-checks the live page/session before trusting that a challenge is
    actually clear -- never takes an operator's "mark resolved" action (or a
    single ``wait_for_clear()`` success) at face value without re-running the
    platform's own check at least once more, since a flaky single check could
    otherwise resume a job straight back into the same block."""

    async def verify(
        self,
        is_clear: Callable[[], Awaitable[bool]],
        *,
        attempts: int | None = None,
        delay_seconds: float = 1.5,
    ) -> bool:
        attempts = attempts if attempts is not None else settings.captcha_verification_recheck_attempts
        for i in range(max(1, attempts)):
            try:
                if not await is_clear():
                    return False
            except Exception as exc:
                _log.warning("event=captcha_verification_check_failed attempt=%d error=%s", i + 1, exc)
                return False
            if i + 1 < attempts:
                await asyncio.sleep(delay_seconds)
        return True


verification_service = CaptchaVerificationService()

__all__ = ["CaptchaVerificationService", "verification_service"]
