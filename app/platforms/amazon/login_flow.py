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
already use, loads the requested marketplace's home page and follows its
"Account & Lists" link to the sign-in form, then leaves that tab alone for
the human to sign in (and solve any verification Amazon shows) directly in
it -- this module never sees credentials. Sign-in is detected from the
profile's auth cookies (no page reloads while the human types), confirmed
once with the same nav-bar label ``AmazonEngine._open_home`` reads on a
short-lived background tab (see ``_wait_for_signin``).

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
from app.platforms import browser_profile_manager, session_manager
from app.platforms.amazon.engine import AmazonEngine, AmazonEngineConfig
from app.platforms.amazon.options import resolve_marketplace
from app.platforms.browser_tasks import describe_launch_error, start_browser_task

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
    start_browser_task(lambda: _run(mp.domain, timeout_seconds), name="amazon-login")
    return {"started": True, **_state}


async def _active_amazon_job() -> str | None:
    """Best-effort: the amazon profile is only ever used by amazon jobs, so
    any non-terminal one is almost certainly the process holding it (there
    is no per-PID job_id to confirm against directly) -- mirrors
    alibaba.login_flow._active_alibaba_job."""
    from app.storage.repositories.job_repository import JobRepository

    jobs = JobRepository()
    try:
        for status in ("running", "queued", "waiting_for_verification"):
            for doc in await jobs.list_by_status({status}):
                if doc.get("platform") == "amazon":
                    return doc.get("job_id")
    except Exception:
        pass
    return None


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
    profile_dir = cfg.profile_dir
    # Advisory only (a peek, not an acquire): engine._launch() below already
    # goes through app.platforms.browser_launch.with_chrome_fallback, which
    # is the actual atomic mutex on this profile (blocking -- it simply
    # waits its turn if a job currently holds it). This just gives the human
    # a clear, immediate reason instead of a silent "opening browser..."
    # that might sit blocked for a while if the profile happens to be busy
    # right now.
    holder = await browser_profile_manager.current_owner(profile_dir) if profile_dir else None
    if holder:
        busy_job = await _active_amazon_job()
        _state.update(active=False, message=(
            f"a running scrape job ({busy_job}) currently has the Amazon browser profile open in "
            "the background -- stop that job or wait for it to finish, then try Log in now again"
            if busy_job else
            "another process is already using the Amazon browser profile -- stop it, then try "
            "Log in now again"
        ))
        return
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
                if await _nav_says_signed_in(engine, page):
                    signed_in = True  # profile already signed in: nothing to wait for
                else:
                    if await _open_signin_form(page):
                        _state["message"] = f"sign in to {mp.domain} in the opened window..."
                    else:
                        _state["message"] = (f"click 'Hello, sign in' / 'Account & Lists' in the opened "
                                             f"window and sign in to {mp.domain}...")
                    await page.bring_to_front()
                    # Waiting watches the profile's cookies -- no page is
                    # reloaded while the human types (an earlier version
                    # re-navigated a second tab every _POLL_SECONDS, which
                    # looked like the page refreshing on its own and could
                    # steal focus mid-login).
                    signed_in = await _wait_for_signin(engine, ctx, timeout_seconds)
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
        _state.update(active=False, message=f"failed to open the login window: {describe_launch_error(exc)}")


async def _nav_says_signed_in(engine: AmazonEngine, page: Page) -> bool:
    """Read the nav-bar label of the page already loaded (no navigation)."""
    try:
        label = await page.locator("#nav-link-accountList-nav-line-1").first.inner_text(timeout=5_000)
    except Exception:
        return False
    engine.session_status = session_manager.status_from_nav_label(label)
    engine.signed_in = engine.session_status is session_manager.SessionStatus.AUTHENTICATED
    return engine.signed_in


async def _open_signin_form(page: Page) -> bool:
    """Take the human's tab to Amazon's sign-in form by following the nav bar's
    own "Hello, sign in / Account & Lists" link: that link carries the
    marketplace-specific sign-in parameters, which a hand-built /ap/signin URL
    would have to duplicate per domain. False when the link isn't there (e.g.
    Amazon showed a CAPTCHA first): the tab is then left as it is."""
    try:
        link = page.locator("#nav-link-accountList").first
        await link.click(timeout=10_000)
        await page.wait_for_load_state("domcontentloaded", timeout=30_000)
    except Exception:
        return False
    return "/ap/" in page.url or await page.locator("#ap_email, #ap_email_login, input[name='email']").count() > 0


def _auth_cookies(cookies: list[dict]) -> dict[str, str]:
    """Amazon's signed-in cookies: at-<market> / sess-at-<market> (at-acbin on
    amazon.in, at-main on amazon.com, ...). They are only issued by a
    completed sign-in, unlike session-id/ubid, which every visitor gets."""
    return {c["name"]: c.get("value", "") for c in cookies
            if c.get("name", "").startswith(("at-", "sess-at-"))}


async def _wait_for_signin(engine: AmazonEngine, ctx, timeout_seconds: float) -> bool:
    """Wait without touching the human's tab: poll the context's cookies, and
    only when the auth cookies change (a sign-in just completed) confirm it
    once with a nav-bar read on a short-lived background tab. A stale auth
    cookie left by an expired session is in the starting snapshot, so it
    never counts as a new sign-in by itself."""
    base = engine.cfg.marketplace.base_url
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    try:
        seen = _auth_cookies(await ctx.cookies(base))
    except Exception:
        seen = {}
    while loop.time() < deadline:
        await asyncio.sleep(_POLL_SECONDS)
        try:
            now = _auth_cookies(await ctx.cookies(base))
        except Exception:
            return False  # window/browser closed by the human
        if not now or now == seen:
            continue
        seen = now
        poll_page = await ctx.new_page()
        try:
            if await _check_signed_in(engine, poll_page):
                return True
        finally:
            try:
                await poll_page.close()
            except Exception:
                pass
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
