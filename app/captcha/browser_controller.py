from __future__ import annotations

from abc import ABC, abstractmethod

from app.captcha.models import CaptchaChallenge
from app.core.config import settings


class BrowserAccessProvider(ABC):
    """Extension point for a future remote-viewing/CDP-relay feature. Not
    implemented in this pass: the browser is already a real, visible, local
    OS window (headed Playwright), and a human sitting at the same machine
    interacts with it directly -- that already satisfies "access to the
    existing browser session through a secure local verification interface".
    A future remote-access implementation plugs in here without touching the
    rest of the CAPTCHA system."""

    @abstractmethod
    async def describe_access(self, challenge: CaptchaChallenge) -> dict:
        """Returns operator-facing instructions for reaching the browser."""


class LocalDesktopBrowserAccess(BrowserAccessProvider):
    """The only provider implemented today: point the operator at the
    already-open, already-visible local browser window for this platform."""

    async def describe_access(self, challenge: CaptchaChallenge) -> dict:
        return {
            "mode": "local_desktop",
            "platform": challenge.platform,
            "profile_dir": settings.profile_for(challenge.platform),
            "instructions": (
                f"The {challenge.platform} browser window is already open on this machine "
                "(headed mode). Switch to it, solve the challenge, then mark this "
                "challenge resolved via `python -m app.tools.captcha_review`."
            ),
        }


class CaptchaBrowserController:
    def __init__(self, provider: BrowserAccessProvider | None = None) -> None:
        self._provider = provider or LocalDesktopBrowserAccess()

    async def describe_access(self, challenge: CaptchaChallenge) -> dict:
        return await self._provider.describe_access(challenge)


browser_controller = CaptchaBrowserController()

__all__ = ["BrowserAccessProvider", "LocalDesktopBrowserAccess", "CaptchaBrowserController", "browser_controller"]
