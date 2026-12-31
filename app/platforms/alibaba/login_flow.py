"""Out-of-band Alibaba CAPTCHA/slider verification for a headless (Docker
worker) run.

Mirrors ``app.platforms.amazon.login_flow``: worker containers always run
headless, so ``AlibabaEngine``'s captcha handling hands off to
``app.captcha`` with ``notify_only=True`` when a slider/"punish" challenge is
hit (see ``AlibabaEngine._wait_for_captcha_clear``) -- a challenge is
created and the job attempt fails right away, but it stays visible (Action
Center / popup) for this module to resolve.

This module only runs from the local API process (a real desktop), not a
worker container. It opens a real, visible Chrome window on the same
persistent profile (``settings.profile_for("alibaba")``) the headless
workers already use, navigates to the *exact page that was actually
blocked* (``CaptchaChallenge.url``, stored by ``captcha_manager`` when the
challenge was detected), and leaves that tab alone for a human to solve the
slider/CAPTCHA directly in it -- this module never automates or solves
anything itself. A generic alibaba.com homepage visit almost never
reproduces an anti-bot block (it's tied to the specific URL/request pattern
that triggered it, not the whole profile), so without the real URL this
window would just show a clean homepage and close itself a couple of
seconds later with nothing for the human to do.

Clearance is detected by polling the human's own already-open tab in place
(``AlibabaEngine._has_captcha(page)`` -- the same full URL/DOM/JS-state
check the live scrape uses), never by navigating a second tab: an earlier
version polled a separate, invisible background tab, but repeatedly
navigating *that* tab to this exact URL was observed to make Alibaba's own
anti-bot JS reload the human's own visible tab too (same origin/session),
wiping out whatever slider progress they had made. Reading the primary
tab's current DOM/JS state in place triggers no navigation at all, so it
doesn't carry that risk -- unlike the HTTP-only fetch this module used to
poll with instead (removed: a bare ``ctx.request.get()`` can't execute
JavaScript, so it could never see the ``punish-component`` DOM element or
``window._config_.action`` that this exact challenge sub-type is actually
detected by -- see ``AlibabaEngine._has_captcha``'s own comment on that --
making it blind to "still blocked" and prone to reporting false clearance
within a poll or two of any "Verify now" click, which then re-dispatched
the whole job from scratch on a session that was never actually unblocked).
A clearance is only trusted after ``_CONSECUTIVE_CLEAR_REQUIRED`` consecutive
clean reads, spaced ``_POLL_SECONDS`` apart, so one transient/inconclusive
read can't resolve a challenge on its own.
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
from app.platforms import browser_profile_manager
from app.platforms.alibaba.engine import AlibabaEngine, EngineConfig
from app.platforms.browser_launch import (
    clear_gpu_shader_caches,
    clear_stale_singleton_lock,
    pids_holding_profile,
    recover_quarantined_profile,
)
from app.platforms.browser_tasks import describe_launch_error, start_browser_task

_log = get_logger("alibaba.login_flow")

_POLL_SECONDS = 2.0
_FALLBACK_URL = "https://www.alibaba.com"
# A single clean read can be a transient DOM state mid-reload/mid-redirect --
# require this many IN A ROW before trusting "cleared" enough to resolve the
# challenge and retry the job.
_CONSECUTIVE_CLEAR_REQUIRED = 3

_state: dict = {"active": False, "message": None, "started_at": None}


def status() -> dict:
    return dict(_state)


async def start_interactive_verification(*, timeout_seconds: float = 900.0) -> dict:
    if _state["active"]:
        return {"started": False, "reason": "a verification window is already open", **_state}
    profile_dir = settings.profile_for("alibaba")
    if pids_holding_profile(profile_dir):
        # A real, live Chrome process -- almost always a headless worker's
        # own in-progress scrape, not an interactive window the human could
        # see or close -- already owns this profile. Launching a second one
        # on the same --user-data-dir just gets silently forwarded to it and
        # exits right away (Playwright surfaces that as a generic
        # TargetClosedError, exit code 21), which looks like a random
        # browser bug rather than what it actually is.
        busy_job = await _active_alibaba_job()
        reason = (
            f"a running scrape job ({busy_job}) currently has the Alibaba browser profile open "
            "in the background -- stop that job or wait for it to finish, then try Verify now again"
            if busy_job else
            "another Chrome process is already running on the Alibaba browser profile -- stop it "
            "(or the scrape job using it), then try Verify now again"
        )
        return {"started": False, "reason": reason, **_state}
    _state.update(active=True, message="opening browser...", started_at=utcnow().isoformat())
    start_browser_task(lambda: _run(timeout_seconds), name="alibaba-verify")
    return {"started": True, **_state}


async def _active_alibaba_job() -> str | None:
    """Best-effort: the alibaba profile is only ever used by alibaba jobs, so
    any non-terminal one is almost certainly the process holding it (there is
    no per-PID job_id to confirm against directly)."""
    from app.storage.repositories.job_repository import JobRepository

    jobs = JobRepository()
    try:
        for status in ("running", "queued", "waiting_for_verification"):
            for doc in await jobs.list_by_status({status}):
                if doc.get("platform") == "alibaba":
                    return doc.get("job_id")
    except Exception:
        pass
    return None


async def _run(timeout_seconds: float) -> None:
    cfg = EngineConfig(
        search_text="", headless=False, browser_channel=settings.browser_channel,
        chrome_profile_dir=settings.profile_for("alibaba"), job_id="",
    )
    # A throwaway engine instance, reusing its own _has_captcha check rather
    # than duplicating Alibaba's detection logic here.
    engine = AlibabaEngine(cfg)
    cleared = False
    target_url = await _blocked_url() or _FALLBACK_URL
    profile_dir = cfg.chrome_profile_dir
    # Non-blocking: a running scrape job's own launch (through
    # app.platforms.browser_launch.with_chrome_fallback) could win the
    # profile in the gap between start_interactive_verification()'s cheap
    # pids_holding_profile() pre-check and this launch -- the window the
    # original bug lived in. Acquiring the SAME lock here, atomically,
    # immediately before the only thing that actually touches the profile,
    # closes that race: either this wins and holds the profile until the
    # window closes, or it fails fast with a clear message instead of a
    # raw Playwright launch failure.
    token = await browser_profile_manager.try_acquire(profile_dir, owner="alibaba-verify-window")
    if token is None:
        busy_job = await _active_alibaba_job()
        _state.update(active=False, message=(
            f"a running scrape job ({busy_job}) currently has the Alibaba browser profile open "
            "in the background -- stop that job or wait for it to finish, then try Verify now again"
            if busy_job else
            "another process is already using the Alibaba browser profile -- stop it, then try "
            "Verify now again"
        ))
        return
    try:
        recover_quarantined_profile(profile_dir)
        clear_stale_singleton_lock(profile_dir)
        clear_gpu_shader_caches(profile_dir)
        async with async_playwright() as pw:
            ctx = await pw.chromium.launch_persistent_context(
                profile_dir, channel=cfg.browser_channel, headless=False,
                args=["--disable-blink-features=AutomationControlled", "--start-maximized"],
            )
            try:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                # Plain one-shot navigation, never the engine's own _goto():
                # that is the automated-scraping retry/throttle loop, wrong
                # for a human-facing window (see amazon.login_flow for the
                # same reasoning).
                try:
                    await page.goto(target_url, wait_until="domcontentloaded", timeout=30_000)
                except Exception:
                    pass
                _state["message"] = "waiting for you to solve the verification in the opened window..."
                await page.bring_to_front()
                cleared = await _wait_for_clear(engine, page, timeout_seconds)
            finally:
                try:
                    await ctx.close()
                except Exception:
                    pass
        _state.update(active=False,
                       message="verification cleared" if cleared else "timed out waiting for verification")
        if cleared:
            await _resolve_and_retry()
    except Exception as exc:
        _log.exception("event=alibaba_login_flow_failed")
        _state.update(active=False, message=f"failed to open the verification window: {describe_launch_error(exc)}")
    finally:
        await browser_profile_manager.release(profile_dir, token)


async def _blocked_url() -> str | None:
    """The exact URL ``captcha_manager`` recorded when it detected the
    challenge, so the verification window reproduces the real block instead
    of a generic homepage (which usually isn't blocked at all and would
    "clear" instantly). Most-recently-detected pending challenge wins when
    more than one is queued."""
    candidates = [
        c for c in await state_repository.pending()
        if c.platform == "alibaba" and c.challenge_type == InterventionType.CAPTCHA_REQUIRED.value and c.url
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda c: c.detected_at).url


async def _wait_for_clear(engine: AlibabaEngine, page, timeout_seconds: float) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    # A short grace period before the very first check, so a human looking
    # at the visible tab has at least a moment to register what's on screen
    # even in the (legitimate) case the block already cleared on its own.
    await asyncio.sleep(3.0)
    consecutive_clear = 0
    while asyncio.get_running_loop().time() < deadline:
        try:
            # Read the human's own already-open, already-visible tab's
            # current DOM/JS state in place -- no navigation, so it can't
            # reset an in-progress slider solve -- via the engine's full
            # detection (URL/body-text markers plus the punish-component
            # DOM element and window._config_.action JS variable the HTTP-
            # only check this used to use could never see).
            if page.is_closed() or await engine._has_captcha(page):
                consecutive_clear = 0
            else:
                consecutive_clear += 1
                if consecutive_clear >= _CONSECUTIVE_CLEAR_REQUIRED:
                    return True
        except Exception:
            # Inconclusive (e.g. a navigation was in flight when read) --
            # never counts as a clear read, and never as "still blocked"
            # either; just retried on the next poll.
            consecutive_clear = 0
        await asyncio.sleep(_POLL_SECONDS)
    return False


async def _resolve_and_retry() -> None:
    """Independently-verified (this module just re-checked the page itself)
    -- so these challenges go straight to RESOLVED, same as
    ``amazon.login_flow._resolve_and_retry``."""
    retried: set[str] = set()
    for challenge in await state_repository.pending():
        if challenge.platform != "alibaba" or challenge.challenge_type != InterventionType.CAPTCHA_REQUIRED.value:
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
            platform="alibaba", event_type=event_type.value,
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
            _log.info("event=job_retry_skipped_already_active job_id=%s status=%s",
                       job_id, current.value)
            return
        await manager.jobs.mark_status(job_id, JobStatus.queued)
        JobManager._dispatch(job_id)
        _log.info("event=job_retried_after_verification job_id=%s", job_id)
    except Exception:
        _log.exception("event=job_retry_after_verification_failed job_id=%s", job_id)


__all__ = ["status", "start_interactive_verification"]
