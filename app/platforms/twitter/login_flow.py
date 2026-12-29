"""Out-of-band Twitter/X login for a headless (Docker worker) run.

Mirrors ``app.platforms.instagram.login_flow``: the worker containers always
run headless, so ``app.platforms.twitter.auth`` hands off to ``app.captcha``
with ``notify_only=True`` whenever it hits a state it cannot resolve itself
(no credentials configured, a fillable password step never showed up, a
post-password CAPTCHA/OTP, ...) -- a challenge is created and the job attempt
fails right away, but the challenge stays visible (Action Center / popup)
instead of vanishing, and ``python -m app.platforms.twitter.auth`` was until
now the only way to resolve it.

This module is what the CAPTCHA & Access screen's "Log in now" button actually
runs. It only runs from the local API process (a real desktop), not a worker
container: it opens a real, visible Chrome window on the same persistent
profile (``settings.twitter_profile_dir``) the headless workers reuse, waits
for the ``auth_token`` session cookie to appear (the same signal
``auth.has_auth_cookies`` already uses), then closes. Credentials are typed by
the human directly into that real X page -- this module never sees them.

Once a session is confirmed, every AUTHENTICATION_REQUIRED Twitter challenge
still waiting is marked resolved and its job is re-queued, so the user doesn't
have to notice, copy a challenge/job id, and resubmit by hand.
"""

from __future__ import annotations

import asyncio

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
from app.platforms.twitter import auth as twitter_auth
from app.platforms.twitter.engine import _STEALTH

_log = get_logger("twitter.login_flow")

_LAUNCH_ARGS = ["--disable-blink-features=AutomationControlled", "--start-maximized"]
_POLL_SECONDS = 2.0

# Single shared instance: one real browser window at a time is the only thing
# that makes sense here (same profile dir behind it).
_state: dict = {"active": False, "message": None, "started_at": None}


def status() -> dict:
    return dict(_state)


async def _log_console(msg) -> None:
    """Surfaces the real page's own JS console output (errors in particular)
    into our logs -- the only way to see e.g. a thrown exception from X's own
    anti-automation checks or a client-side validation failure that never
    reaches the backend at all."""
    if msg.type in ("error", "warning"):
        _log.info("event=twitter_login_console type=%s text=%s", msg.type, (msg.text or "")[:300])


async def _log_login_response(response) -> None:
    """X's whole stepped login flow (password / "confirm your account" /
    2FA / ...) runs through one XHR endpoint
    (``.../i/api/1.1/onboarding/task.json``) that returns the next subtask or
    an error -- logging its status/body is the only way to tell a silent
    server-side rejection (bad value, rate limit, risk block) apart from a
    client-side click that never even sent a request."""
    url = response.url
    if "onboarding/task.json" not in url and "api/1.1/account" not in url and response.status < 400:
        return
    try:
        body = (await response.text())[:1500]
    except Exception:
        body = "<unavailable>"
    _log.info("event=twitter_login_api_response status=%d url=%s body=%s", response.status, url, body)


async def start_interactive_login(*, timeout_seconds: float = 900.0) -> dict:
    if _state["active"]:
        return {"started": False, "reason": "a login window is already open", **_state}
    _state.update(active=True, message="opening browser...", started_at=utcnow().isoformat())
    start_browser_task(lambda: _run(timeout_seconds), name="twitter-login")
    return {"started": True, **_state}


async def _run(timeout_seconds: float) -> None:
    base_url = settings.twitter_base_url.rstrip("/")
    profile_dir = settings.twitter_profile_dir or settings.profile_for("twitter")
    try:
        async with async_playwright() as pw:
            async def _on_context(c):
                await c.add_init_script(_STEALTH)

            ctx, browser, _route = await net_routing.open_routed_context(
                pw, "twitter", headless=False, channel=settings.browser_channel,
                profile_dir=profile_dir, user_agent=random_user_agent(),
                launch_args=_LAUNCH_ARGS, viewport={"width": 1440, "height": 900},
                on_context=_on_context,
            )
            try:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                page.on("console", _log_console)
                page.on("response", _log_login_response)
                await page.goto(f"{base_url}/i/flow/login", wait_until="domcontentloaded")
                if await twitter_auth.has_auth_cookies(ctx, base_url):
                    # Profile already carries a session (e.g. a previous
                    # "Log in now" run, or the dummy account was set up via
                    # the CLI tool already) -- X's own login flow usually
                    # redirects straight past this page in that case, nothing
                    # to wait for.
                    authenticated = True
                else:
                    _state["message"] = "waiting for you to log in in the opened window..."
                    authenticated = await _wait_for_auth(ctx, base_url, timeout_seconds)
            finally:
                for closer in (ctx.close, browser.close if browser is not None else None):
                    if closer is None:
                        continue
                    try:
                        await closer()
                    except Exception:
                        pass
        _state.update(active=False,
                       message="logged in" if authenticated
                       else "no session detected (window closed or timed out) -- click \"Log in now\" to try again")
        if authenticated:
            await _resolve_and_retry()
    except Exception as exc:
        _log.exception("event=twitter_login_flow_failed")
        _state.update(active=False, message=f"failed to open the login window: {describe_launch_error(exc)}")


async def _wait_for_auth(ctx, base_url: str, timeout_seconds: float) -> bool:
    # Reads ctx.cookies() directly instead of going through
    # twitter_auth.has_auth_cookies(), which swallows its own exception and
    # returns a plain False -- indistinguishable from "still waiting for the
    # human to log in". That made closing the browser window look identical
    # to a normal in-progress login for up to the full timeout_seconds (15
    # minutes by default): _state["active"] stayed True that whole time, so
    # every "Log in now" click in between silently no-op'd (see
    # start_interactive_login's "already open" guard). Catching the
    # exception here instead lets a closed window be detected within one
    # poll interval, same pattern as instagram/amazon's own login_flow.
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while asyncio.get_running_loop().time() < deadline:
        try:
            cookies = await ctx.cookies([base_url, "https://twitter.com"])
        except Exception:
            _log.info("event=twitter_login_window_closed")
            return False  # the human closed the window
        if "auth_token" in {c.get("name") for c in cookies if c.get("value")}:
            return True
        await asyncio.sleep(_POLL_SECONDS)
    return False


async def _resolve_and_retry() -> None:
    """Independently-verified (this module just confirmed the auth_token
    cookie itself) -- so these challenges go straight to RESOLVED, same as
    ``instagram.login_flow._resolve_and_retry``."""
    retried: set[str] = set()
    for challenge in await state_repository.pending():
        if challenge.platform != "twitter" or challenge.challenge_type != InterventionType.AUTHENTICATION_REQUIRED.value:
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
            platform="twitter", event_type=event_type.value,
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
