from __future__ import annotations

from abc import ABC, abstractmethod

from app.captcha.models import CaptchaChallenge, InterventionType
from app.core.config import settings
from app.storage.repositories.job_repository import JobRepository

_jobs = JobRepository()


async def _job_marketplace(job_id: str) -> str | None:
    """Amazon has five marketplace domains sharing one Chrome profile
    (cookies are domain-scoped) -- the operator needs to know which one a
    stuck job actually requested before clicking "Log in now", since signing
    in to the wrong domain won't clear this challenge."""
    try:
        job = await _jobs.get(job_id)
        return ((job or {}).get("request") or {}).get("search", {}).get("marketplace")
    except Exception:
        return None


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
        # Instagram's very first login (no stored session yet) runs through
        # the headless Docker worker containers in this deployment, which
        # have no window to show at all -- unlike every other challenge here,
        # there is no already-open browser to switch to. The only way to
        # clear it is the separate "Log in now" action (app.platforms.
        # instagram.login_flow), which opens its own window from the API
        # process (the one process in this deployment with a real desktop).
        if challenge.platform == "instagram" and challenge.challenge_type == InterventionType.AUTHENTICATION_REQUIRED.value:
            return {
                "mode": "remote_trigger",
                "platform": challenge.platform,
                "profile_dir": settings.profile_for("instagram"),
                "instructions": (
                    "This job ran in a headless worker with no browser window to show. Click "
                    "\"Log in now\" here (or POST /captcha/instagram/login) to open a real Chrome "
                    "window and sign in directly in it -- this app never sees, stores, or logs "
                    "what you type. Once you're logged in, close that window; the matching "
                    "request(s) resolve automatically and the job retries on its own."
                ),
            }
        # Amazon reduces/caps the reviews shown to a signed-out visitor (not
        # a block page), so a first-ever sign-in also runs through the
        # headless worker with no window to show -- same "no browser to
        # switch to" situation as Instagram's very first login above.
        if challenge.platform == "amazon" and challenge.challenge_type == InterventionType.AUTHENTICATION_REQUIRED.value:
            marketplace = await _job_marketplace(challenge.job_id)
            return {
                "mode": "remote_trigger",
                "platform": challenge.platform,
                "marketplace": marketplace,
                "profile_dir": settings.profile_for("amazon"),
                "instructions": (
                    "This job ran in a headless worker with no browser window to show, and Amazon "
                    f"limits reviews shown to signed-out visitors. Click \"Log in now\" here (or POST "
                    f"/captcha/amazon/login) to open a real Chrome window on "
                    f"{marketplace or 'the marketplace this job used'} and sign in directly in it -- "
                    "this app never sees, stores, or logs what you type. Once you're signed in, close "
                    "that window; the matching request(s) resolve automatically and the job retries "
                    "on its own."
                ),
            }
        # Alibaba and Samsung scraping jobs also always run in the headless
        # Docker workers, so a slider/bot-check CAPTCHA mid-run hits the same
        # "no browser to switch to" situation -- resolved the same way, via
        # their own out-of-band verification windows.
        if challenge.platform in ("alibaba", "samsung") and challenge.challenge_type == InterventionType.CAPTCHA_REQUIRED.value:
            return {
                "mode": "remote_trigger",
                "platform": challenge.platform,
                "profile_dir": settings.profile_for(challenge.platform),
                "instructions": (
                    "This job ran in a headless worker with no browser window to show. Click "
                    f"\"Verify now\" here (or POST /captcha/{challenge.platform}/verify) to open a "
                    "real Chrome window and solve the verification directly in it -- this app never "
                    "automates or solves it for you. Once it's cleared, close that window; the "
                    "matching request(s) resolve automatically and the job retries on its own."
                ),
            }
        return {
            "mode": "local_desktop",
            "platform": challenge.platform,
            "profile_dir": settings.profile_for(challenge.platform),
            "instructions": (
                f"The {challenge.platform} browser window is already open on this machine "
                "(headed mode). Switch to it and complete the request there -- type any "
                "username/password/OTP directly into that window, never here. This app "
                "never sees, stores, or logs what you type. Once it's done, come back and "
                "click \"Mark resolved\" (CAPTCHA & Access, or `python -m "
                "app.tools.captcha_review` from the CLI)."
            ),
        }


class CaptchaBrowserController:
    def __init__(self, provider: BrowserAccessProvider | None = None) -> None:
        self._provider = provider or LocalDesktopBrowserAccess()

    async def describe_access(self, challenge: CaptchaChallenge) -> dict:
        return await self._provider.describe_access(challenge)


browser_controller = CaptchaBrowserController()

__all__ = ["BrowserAccessProvider", "LocalDesktopBrowserAccess", "CaptchaBrowserController", "browser_controller"]
