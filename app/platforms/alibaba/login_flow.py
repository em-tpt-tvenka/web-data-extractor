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
seconds later with nothing for the human to do. Clearance is detected by
polling the same URL/body-text classification ``AlibabaEngine._has_captcha``
uses, via a plain context-level HTTP fetch (``AlibabaEngine.
_has_captcha_via_request``) rather than a second tab -- an earlier version
polled on a separate, invisible background tab instead, but repeatedly
navigating it to this exact URL was observed to make Alibaba's own anti-bot
JS reload the human's own visible tab too (same origin/session), wiping out
whatever slider progress they had made.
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
    try:
        recover_quarantined_profile(cfg.chrome_profile_dir)
        clear_stale_singleton_lock(cfg.chrome_profile_dir)
        clear_gpu_shader_caches(cfg.chrome_profile_dir)
        async with async_playwright() as pw:
            ctx = await pw.chromium.launch_persistent_context(
                cfg.chrome_profile_dir, channel=cfg.browser_channel, headless=False,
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
                cleared = await _wait_for_clear(engine, ctx, target_url, timeout_seconds)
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


async def _wait_for_clear(engine: AlibabaEngine, ctx, target_url: str, timeout_seconds: float) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    # A short grace period before the very first check, so a human looking
    # at the visible tab has at least a moment to register what's on screen
    # even in the (legitimate) case the block already cleared on its own.
    await asyncio.sleep(3.0)
    while asyncio.get_running_loop().time() < deadline:
        try:
            # A plain context-level HTTP fetch, not a second tab/page: an
            # earlier version polled by repeatedly navigating a separate,
            # invisible tab to this exact URL, which -- sharing the same
            # origin/session as the human's own visible tab -- was observed
            # to make Alibaba's own anti-bot JS reload that visible tab too,
            # wiping out whatever progress the human had made solving the
            # slider. A bare HTTP fetch has no tab/page lifecycle at all, so
            # it can't trigger that.
            if not await engine._has_captcha_via_request(ctx, target_url):
                return True
        except Exception:
            pass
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
