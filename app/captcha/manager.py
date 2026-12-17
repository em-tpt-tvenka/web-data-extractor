from __future__ import annotations

from collections.abc import Awaitable, Callable

from app.captcha.job_coordinator import CaptchaJobCoordinator, job_coordinator
from app.captcha.models import CaptchaUnresolvedError  # re-exported for platform engines
from app.core.config import settings


class CaptchaManager:
    """The single facade every platform engine imports. Wires
    CaptchaJobCoordinator to the orchestrator's own job-cancellation signal so
    a long human-verification wait observes cancellation without every
    platform engine having to wire that up itself."""

    def __init__(self, coordinator: CaptchaJobCoordinator | None = None) -> None:
        self._coordinator = coordinator or job_coordinator

    async def handle_challenge(
        self,
        *,
        platform: str,
        job_id: str,
        page_text: str | None = None,
        status_code: int | None = None,
        url: str = "",
        headless: bool,
        wait_for_clear: Callable[[], Awaitable[bool]] | None = None,
        checkpoint_kind: str | None = None,
        attempt: int = 1,
        max_retries: int = 0,
        wait_seconds: float | None = None,
        cancel_requested: Callable[[], Awaitable[bool]] | None = None,
        notify_only: bool = False,
    ) -> bool:
        async def _combined_cancel_requested() -> bool:
            # Always checks the orchestrator's own cross-process-safe
            # cancellation flag (job_id-based, Redis-backed under Celery) so
            # every platform gets this for free; an engine-supplied
            # cancel_requested (e.g. Twitter's own run_id-based check) is
            # additionally honoured rather than overridden, since the two can
            # legitimately differ (a narrower/earlier-firing condition).
            from app.orchestrator.cancellation import is_cancel_requested
            if await is_cancel_requested(job_id):
                return True
            if cancel_requested is not None:
                return await cancel_requested()
            return False

        # A deployment-wide kill switch for the new pause/notify/wait machinery:
        # disabled, a detected challenge is still detected and still fails the
        # attempt (same as today's headless behaviour) instead of being
        # silently treated as cleared -- it never papers over a real block.
        effective_headless = headless or not settings.captcha_system_enabled
        # Same kill switch applies to the notify-only path: disabled, there is
        # no Action Center entry to resolve from either, so this collapses
        # back to a plain immediate failure.
        effective_notify_only = notify_only and settings.captcha_system_enabled

        return await self._coordinator.handle_challenge(
            platform=platform, job_id=job_id, page_text=page_text, status_code=status_code, url=url,
            headless=effective_headless, wait_for_clear=wait_for_clear, checkpoint_kind=checkpoint_kind,
            attempt=attempt, max_retries=max_retries, cancel_requested=_combined_cancel_requested,
            wait_seconds=wait_seconds, notify_only=effective_notify_only,
        )


captcha_manager = CaptchaManager()

__all__ = ["CaptchaManager", "CaptchaUnresolvedError", "captcha_manager"]
