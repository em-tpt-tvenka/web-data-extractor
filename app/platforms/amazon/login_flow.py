"""Out-of-band Amazon sign-in for a headless (Docker worker) run.

Mirrors ``app.platforms.instagram.login_flow``: the worker containers always
run headless, so ``AmazonEngine._ensure_signed_in`` hands off to
``app.captcha`` with ``notify_only=True`` when ``self.signed_in is False`` --
a challenge is created and the job attempt fails right away (by design: this
app does not fall back to signed-out, under-counted review scraping -- see
the "hard-fail until login succeeds" decision), but the challenge stays
visible (Action Center / popup) for this module to resolve.

This module only runs from the local API process (a real desktop), not a
worker container. It opens a real, visible Chrome window on the same
persistent profile (``settings.profile_for("amazon")``) the headless workers
already use and navigates it once to the requested marketplace's home page,
then leaves that tab alone for the human to sign in (and solve any
verification Amazon shows) directly in it -- this module never sees
credentials. Sign-in is detected by polling the same nav-bar label
``AmazonEngine._open_home`` reads, but on a separate, invisible background
tab (see ``_check_signed_in``), never on the human's own tab.

Amazon has five marketplace domains sharing one Chrome profile (cookies are
domain-scoped, so signing in to amazon.in does not sign in to amazon.com);
``start_interactive_login(marketplace=...)`` opens the specific domain a
stuck job needs, and only resolves/retries challenges for jobs that
requested that same marketplace once sign-in there is confirmed -- a job
waiting on a different Amazon marketplace stays pending.
"""

from __future__ import annotations

import asyncio

from playwright.async_api import Page, async_playwright

from app.captcha.event_repository import event_repository
from app.captcha.models import ChallengeState, InterventionEvent, InterventionEventType, InterventionType, utcnow
from app.captcha.state_repository import state_repository
from app.core import identifiers
from app.core.config import settings
from app.core.logging import get_logger
from app.platforms import session_manager
from app.platforms.amazon.engine import AmazonEngine, AmazonEngineConfig
from app.platforms.amazon.options import resolve_marketplace

_log = get_logger("amazon.login_flow")

_POLL_SECONDS = 2.0

# One shared instance: one real browser window at a time is the only thing
# that makes sense here (same profile dir behind every marketplace).
_state: dict = {"active": False, "message": None, "started_at": None, "marketplace": None}


def status() -> dict:
    return dict(_state)


async def start_interactive_login(*, marketplace: str = "amazon.in", timeout_seconds: float = 900.0) -> dict:
    if _state["active"]:
        return {"started": False, "reason": "a login window is already open", **_state}
    mp = resolve_marketplace(marketplace)  # raises ValueError for an unsupported domain
    _state.update(active=True, message="opening browser...", started_at=utcnow().isoformat(),
                  marketplace=mp.domain)
    asyncio.create_task(_run(mp.domain, timeout_seconds))
    return {"started": True, **_state}


async def _run(marketplace: str, timeout_seconds: float) -> None:
    mp = resolve_marketplace(marketplace)
    cfg = AmazonEngineConfig(
        marketplace=mp, search_text="", headless=False,
        browser_channel=settings.browser_channel, profile_dir=settings.profile_for("amazon"),
        job_id="",
    )
    # A throwaway engine instance, reusing its own _launch/_open_home rather
    # than duplicating Amazon's launch options and signed-in detection here.
    engine = AmazonEngine(cfg)
    signed_in = False
    try:
        async with async_playwright() as pw:
            ctx = await engine._launch(pw)
            try:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                # Plain one-shot navigation, not engine._open_home()/_goto():
                # _goto is the automated-scraping retry/throttle-detection
                # loop (up to 3 attempts, each up to 90s, with backoff) -- on
                # a human-facing window it silently reloaded past whatever
                # Amazon actually showed (a throttle/verification page,
                # e.g.) instead of ever leaving it on screen for the human to
                # see and solve. A real sign-in/CAPTCHA page must stay put.
                try:
                    await page.goto(mp.base_url + "/", wait_until="domcontentloaded", timeout=30_000)
                except Exception:
                    pass  # even on failure, leave the tab as-is for the human to navigate manually
                _state["message"] = f"waiting for you to sign in to {mp.domain} in the opened window..."
                # Polling re-checks sign-in status on its OWN background tab,
                # never on `page` -- _open_home does a full navigation every
                # call, which on the human's own tab was yanking them back to
                # the homepage mid-login every _POLL_SECONDS (wiping out
                # whatever page/form they were on).
                poll_page = await ctx.new_page()
                try:
                    await page.bring_to_front()
                    signed_in = await _wait_for_signin(engine, poll_page, timeout_seconds)
                finally:
                    try:
                        await poll_page.close()
                    except Exception:
                        pass
            finally:
                try:
                    await ctx.close()
                except Exception:
                    pass
        _state.update(active=False,
                       message="signed in" if signed_in else "timed out waiting for sign-in")
        if signed_in:
            await _resolve_and_retry(marketplace)
    except Exception as exc:
        _log.exception("event=amazon_login_flow_failed")
        _state.update(active=False, message=f"failed to open the login window: {exc}")


async def _wait_for_signin(engine: AmazonEngine, poll_page: Page, timeout_seconds: float) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while asyncio.get_running_loop().time() < deadline:
        if await _check_signed_in(engine, poll_page):
            return True
        await asyncio.sleep(_POLL_SECONDS)
    return False


async def _check_signed_in(engine: AmazonEngine, poll_page: Page) -> bool:
    """Lightweight signed-in check for the background poll tab: a single
    plain navigation + nav-bar read, never engine._open_home()/_goto()'s
    automated-scraping retry/throttle/block handling (up to 3 attempts, each
    up to 90s, with backoff) -- on every poll tick that could eat minutes of
    the sign-in wait without ever re-checking, and on a transient Amazon
    hiccup even raise BlockedError. This tab only reads a label; it never
    needs that machinery."""
    try:
        await poll_page.goto(engine.cfg.marketplace.base_url + "/", wait_until="domcontentloaded", timeout=20_000)
        label = await poll_page.locator("#nav-link-accountList-nav-line-1").first.inner_text(timeout=3_000)
    except Exception:
        return False
    status = session_manager.status_from_nav_label(label)
    engine.session_status = status
    engine.signed_in = status is session_manager.SessionStatus.AUTHENTICATED
    return engine.signed_in


async def _resolve_and_retry(marketplace: str) -> None:
    """Independently-verified (this module just re-opened the home page
    itself and read a signed-in nav label) -- so these challenges go
    straight to RESOLVED, same as
    ``instagram.login_flow._resolve_and_retry``."""
    retried: set[str] = set()
    for challenge in await state_repository.pending():
        if challenge.platform != "amazon" or challenge.challenge_type != InterventionType.AUTHENTICATION_REQUIRED.value:
            continue
        if await _job_marketplace(challenge.job_id) != marketplace:
            continue  # this job needs a different Amazon marketplace domain
        await state_repository.set_state(
            challenge.challenge_id, ChallengeState.RESOLVED.value,
            resolved_at=utcnow(), resolution_method="auto_detected",
        )
        await _record_event(challenge.challenge_id, challenge.job_id, InterventionEventType.AUTHENTICATION_SUCCEEDED)
        await _record_event(challenge.challenge_id, challenge.job_id, InterventionEventType.JOB_RESUMED)
        if challenge.job_id and challenge.job_id not in retried:
            retried.add(challenge.job_id)
            await _retry_job(challenge.job_id)


async def _job_marketplace(job_id: str) -> str | None:
    from app.orchestrator.job_manager import JobManager
    try:
        job = await JobManager().jobs.get(job_id)
        return ((job or {}).get("request") or {}).get("search", {}).get("marketplace")
    except Exception:
        return None


async def _record_event(challenge_id: str, job_id: str, event_type: InterventionEventType) -> None:
    try:
        await event_repository.create(InterventionEvent(
            event_id=identifiers.intervention_event_id(), job_id=job_id, challenge_id=challenge_id,
            platform="amazon", event_type=event_type.value,
        ))
    except Exception:
        _log.exception("event=intervention_event_record_failed challenge_id=%s", challenge_id)


async def _retry_job(job_id: str) -> None:
    from app.orchestrator.job_manager import JobManager
    from app.schemas.scraping import JobStatus, TERMINAL_JOB_STATUSES

    manager = JobManager()
    try:
        job = await manager.jobs.get(job_id)
        current = JobStatus(job["status"]) if job else None
        if current is not None and current not in TERMINAL_JOB_STATUSES:
            # Already running/queued -- e.g. a second "Log in now" click (or
            # a leftover duplicate challenge) while an earlier retry for the
            # same job_id is still in flight.
            _log.info("event=job_retry_skipped_already_active job_id=%s status=%s",
                       job_id, current.value)
            return
        await manager.jobs.mark_status(job_id, JobStatus.queued)
        JobManager._dispatch(job_id)
        _log.info("event=job_retried_after_login job_id=%s", job_id)
    except Exception:
        _log.exception("event=job_retry_after_login_failed job_id=%s", job_id)


__all__ = ["status", "start_interactive_login"]
