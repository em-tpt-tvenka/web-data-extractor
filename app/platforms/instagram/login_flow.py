"""Out-of-band Instagram login for a headless (Docker worker) run.

The worker containers (``app/workers/``) always run headless -- there is no
OS window inside them for a human to use. ``InstagramEngine._ensure_logged_in``
already detects this and hands off to ``app.captcha`` with ``notify_only=True``:
a challenge is created and the job attempt fails right away, but the
challenge stays visible (Action Center / popup) instead of vanishing.

This module is what a human actually resolves that challenge with. It only
runs from the local API process (``app/main.py``'s uvicorn, started directly
on the host, not in Docker -- see ``Dockerfile``'s own comment), which *does*
have a real desktop: it opens a real, visible Chrome window on the same
persistent profile (``settings.profile_for("instagram")``) the headless
workers reuse (that directory is bind-mounted into every worker container),
waits for a sessionid cookie to appear, then closes. Credentials are typed by
the human directly into that real Instagram page -- this module never sees
them.

Once a session is confirmed, every AUTHENTICATION_REQUIRED Instagram
challenge still waiting is marked resolved and its job is re-queued, so the
user doesn't have to notice, copy a challenge/job id, and resubmit by hand.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from playwright.async_api import async_playwright

from app.captcha.event_repository import event_repository
from app.captcha.models import ChallengeState, InterventionEvent, InterventionEventType, InterventionType, utcnow
from app.captcha.state_repository import state_repository
from app.core import identifiers
from app.core.config import settings
from app.core.logging import get_logger
from app.platforms import net_routing
from app.platforms.browser import random_user_agent
from app.platforms.browser_tasks import describe_launch_error, start_browser_task
from app.platforms.instagram.engine import BASE, UA, _STEALTH

_log = get_logger("instagram.login_flow")

_LAUNCH_ARGS = ["--disable-blink-features=AutomationControlled", "--start-maximized"]
_POLL_SECONDS = 2.0

# Single shared instance: one real browser window at a time is the only thing
# that makes sense here (same profile dir behind it).
_state: dict = {"active": False, "message": None, "started_at": None}


def status() -> dict:
    return dict(_state)


async def start_interactive_login(*, timeout_seconds: float = 900.0) -> dict:
    if _state["active"]:
        return {"started": False, "reason": "a login window is already open", **_state}
    _state.update(active=True, message="opening browser...", started_at=utcnow().isoformat())
    start_browser_task(lambda: _run(timeout_seconds), name="instagram-login")
    return {"started": True, **_state}


async def _run(timeout_seconds: float) -> None:
    channel = settings.instagram_browser_channel
    profile_dir = settings.profile_for("instagram" if channel == "chrome" else f"instagram_{channel}")
    try:
        async with async_playwright() as pw:
            async def _on_context(c):
                await c.add_init_script(_STEALTH)

            ctx, browser, _route = await net_routing.open_routed_context(
                pw, "instagram", headless=False, channel=channel, profile_dir=profile_dir,
                user_agent=(None if channel.startswith("msedge") else random_user_agent(UA)),
                launch_args=_LAUNCH_ARGS, on_context=_on_context,
            )
            try:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                await page.goto(f"{BASE}/accounts/login/", wait_until="domcontentloaded")
                _state["message"] = "waiting for you to log in in the opened window..."
                sessionid = await _wait_for_session(ctx, timeout_seconds)
            finally:
                for closer in (ctx.close, browser.close if browser is not None else None):
                    if closer is None:
                        continue
                    try:
                        await closer()
                    except Exception:
                        pass
        _state.update(active=False,
                       message="logged in" if sessionid else "timed out waiting for login")
        if sessionid:
            # Instagram sometimes issues a session-only sessionid (no
            # Expires/Max-Age) -- Chrome drops that from its on-disk cookie
            # store the moment this browser closes above, so a headless
            # worker reading only the shared profile directory afterward
            # would never see it, even though login just succeeded. Handing
            # off the value captured live, right here, sidesteps that
            # entirely: InstagramEngine._login_with_pending_handoff reads
            # and consumes this file on the worker's next attempt, injecting
            # the cookie directly into its own context -- the same mechanism
            # INSTAGRAM_SESSIONID/_login_with_session_cookie already uses.
            _write_session_handoff(profile_dir, sessionid)
            await _resolve_and_retry()
    except Exception as exc:
        _log.exception("event=login_flow_failed")
        _state.update(active=False, message=f"failed to open the login window: {describe_launch_error(exc)}")


async def _wait_for_session(ctx, timeout_seconds: float) -> str | None:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while asyncio.get_running_loop().time() < deadline:
        try:
            cookies = await ctx.cookies(BASE)
        except Exception:
            return None  # the human closed the window
        for c in cookies:
            if c["name"] == "sessionid" and c.get("value"):
                return c["value"]
        await asyncio.sleep(_POLL_SECONDS)
    return None


def _write_session_handoff(profile_dir: str, sessionid: str) -> None:
    try:
        path = Path(profile_dir) / ".pending_sessionid.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"sessionid": sessionid}), encoding="utf-8")
    except Exception:
        _log.exception("event=session_handoff_write_failed")


async def _resolve_and_retry() -> None:
    """Independently-verified (this module just confirmed the sessionid
    cookie itself) -- so these challenges go straight to RESOLVED, the same
    destination CaptchaJobCoordinator's own verified wait loop reaches, not
    through the softer 'operator_confirmed, re-check before trusting' path
    that's for an operator's unverified claim."""
    retried: set[str] = set()
    for challenge in await state_repository.pending():
        if challenge.platform != "instagram" or challenge.challenge_type != InterventionType.AUTHENTICATION_REQUIRED.value:
            continue
        await state_repository.set_state(
            challenge.challenge_id, ChallengeState.RESOLVED.value,
            resolved_at=utcnow(), resolution_method="auto_detected",
        )
        await _record_event(challenge.challenge_id, challenge.job_id, InterventionEventType.AUTHENTICATION_SUCCEEDED)
        await _record_event(challenge.challenge_id, challenge.job_id, InterventionEventType.JOB_RESUMED)
        if challenge.job_id and challenge.job_id not in retried:
            retried.add(challenge.job_id)
            await _retry_job(challenge.job_id)


async def _record_event(challenge_id: str, job_id: str, event_type: InterventionEventType) -> None:
    try:
        await event_repository.create(InterventionEvent(
            event_id=identifiers.intervention_event_id(), job_id=job_id, challenge_id=challenge_id,
            platform="instagram", event_type=event_type.value,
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
            # same job_id is still in flight. Dispatching again here would
            # run two concurrent attempts of the same job.
            _log.info("event=job_retry_skipped_already_active job_id=%s status=%s",
                       job_id, current.value)
            return
        await manager.jobs.mark_status(job_id, JobStatus.queued)
        JobManager._dispatch(job_id)
        _log.info("event=job_retried_after_login job_id=%s", job_id)
    except Exception:
        _log.exception("event=job_retry_after_login_failed job_id=%s", job_id)


__all__ = ["status", "start_interactive_login"]
