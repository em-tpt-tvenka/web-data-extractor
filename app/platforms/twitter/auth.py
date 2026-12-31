"""Dummy Twitter/X account session management.

Twitter/X gates search (`/search`), replies, and full timelines behind an
authenticated session. This module supports authenticating with a dedicated
dummy X account in three compliant ways (never bypassing CAPTCHAs or anti-bot
challenges):

1. Persistent Chrome profile (`settings.twitter_profile_dir`, default
   `local_data/profiles/twitter`): sign in or create the dummy account once
   in a visible browser via `python -m app.platforms.twitter.auth` (or by
   running a job with `browser_headless=false`), and reuse the warm session.
2. Session cookies (`TWITTER_AUTH_TOKEN` + `TWITTER_CT0` in `.env`).
3. Dummy account credentials (`TWITTER_USERNAME`, `TWITTER_PASSWORD`, optional
   `TWITTER_EMAIL` in `.env`) filled into X's standard `/i/flow/login` form.
"""

from __future__ import annotations

import argparse
import asyncio
import re
from collections.abc import Awaitable, Callable

from playwright.async_api import BrowserContext, Page, async_playwright

from app.captcha.manager import CaptchaUnresolvedError, captcha_manager
from app.core.config import settings
from app.core.exceptions import JobCancelledError, ScrapingError
from app.core.logging import get_logger
from app.platforms import access_challenge
from app.platforms.browser_launch import with_chrome_fallback

_log = get_logger("twitter.auth")

# Async check "was this job cancelled?" (None: not run as a job, e.g. the CLI).
StopCheck = Callable[[], Awaitable[bool]] | None

_CHALLENGE_RE = re.compile(
    r"arkose|captcha|are you a human|verify your identity|suspicious|unusual login|"
    r"something is not right|confirmation code|verification code|enter the code|"
    r"we sent|check your email|check your phone|enter code|one-time code|otp",
    re.I,
)


async def has_auth_cookies(ctx: BrowserContext, base_url: str = "https://x.com") -> bool:
    try:
        cookies = await ctx.cookies([base_url, "https://twitter.com"])
    except Exception:
        return False
    names = {c.get("name") for c in cookies if c.get("value")}
    return "auth_token" in names


async def inject_session_cookies(
    ctx: BrowserContext,
    *,
    auth_token: str | None,
    ct0: str | None,
) -> bool:
    if not auth_token or not ct0:
        return False
    cookies = []
    for domain in (".x.com", ".twitter.com"):
        cookies.append({
            "name": "auth_token",
            "value": auth_token.strip(),
            "domain": domain,
            "path": "/",
            "httpOnly": True,
            "secure": True,
            "sameSite": "None",
        })
        cookies.append({
            "name": "ct0",
            "value": ct0.strip(),
            "domain": domain,
            "path": "/",
            "httpOnly": False,
            "secure": True,
            "sameSite": "Lax",
        })
    await ctx.add_cookies(cookies)
    _log.info("event=twitter_cookies_injected count=%d", len(cookies))
    return True


async def _goto_classifying_blocks(
    page: Page,
    url: str,
    *,
    job_id: str,
    headless: bool,
    wait_until: str = "domcontentloaded",
    timeout_ms: int = 20_000,
    _retried: bool = False,
) -> int | None:
    """Navigate, capturing the HTTP response status even when ``page.goto()``
    raises -- Chromium surfaces a blocked response as
    ``net::ERR_HTTP_RESPONSE_CODE_FAILURE`` rather than returning it
    normally, so the status has to be read off the 'response' event instead
    of the (never-returned) Response object.

    On a raised exception, classifies the captured status via the same
    ``access_challenge.classify_response`` every other platform uses:
    - Not a recognized access-restriction signature (or no response was ever
      received at all, so ``status`` stayed None) -- a genuine network-level
      failure (DNS/TLS/connection-refused/timeout/etc), never assumed to be
      an access block. Re-raised unchanged so it is classified as
      ``network_error`` upstream, per "do not immediately conclude the IP is
      blocked."
    - A recognized restriction (HTTP 403/429/503) -- routed through
      ``captcha_manager.handle_challenge`` to reuse the existing detection/
      persistence/notification system, with exactly one bounded backoff
      retry of this same navigation. A second consecutive block after that
      retry raises ``CaptchaUnresolvedError`` immediately (``max_retries=0``)
      instead of retrying again, per "do not repeatedly retry the same
      failed login request."
    """
    status: int | None = None

    def _capture(resp) -> None:
        nonlocal status
        if resp.url.split("?", 1)[0].rstrip("/") == url.split("?", 1)[0].rstrip("/"):
            status = resp.status

    async def _recover_or_raise(detection, exc: Exception | None) -> int | None:
        _log.warning(
            "event=twitter_nav_blocked url=%s status=%s reason=%s retried=%s",
            url[:80], status, detection.reason, _retried,
        )
        try:
            await captcha_manager.handle_challenge(
                platform="twitter", job_id=job_id, status_code=status, url=url,
                headless=headless, wait_for_clear=None, max_retries=0 if _retried else 1,
            )
        except CaptchaUnresolvedError as unresolved:
            if not _retried:
                raise
            # On the second consecutive block, handle_challenge(max_retries=0)
            # always raises here with a generic "exhausted 0 retries" message
            # -- technically accurate about *that* call, but misleading on its
            # own since it reads as if no retry ever happened. One bounded
            # backoff + retry already ran (the first call above, max_retries=1);
            # say so explicitly so an operator reading the job's error field
            # isn't left thinking the retry mechanism never fired.
            raise CaptchaUnresolvedError(
                f"twitter: {url} still returned HTTP {status} after one bounded "
                "backoff retry -- confirmed access restriction, not a retry "
                "configuration problem"
            ) from unresolved
        return await _goto_classifying_blocks(
            page, url, job_id=job_id, headless=headless, wait_until=wait_until,
            timeout_ms=timeout_ms, _retried=True,
        )

    page.on("response", _capture)
    try:
        resp = await page.goto(url, wait_until=wait_until, timeout=timeout_ms)
        if resp is not None:
            status = resp.status
        # Chromium usually raises for a blocked navigation (the except branch
        # below), but not every case is guaranteed to -- classify here too so
        # a goto() that returns normally with e.g. status=403 is never
        # mistaken for a successful load.
        detection = access_challenge.classify_response(None, status=status, url=url)
        if detection.blocked:
            return await _recover_or_raise(detection, None)
        return status
    except Exception as exc:
        detection = access_challenge.classify_response(None, status=status, url=url)
        if not detection.blocked:
            # Not a recognized access-restriction signature (or no response
            # was ever received at all) -- a genuine network-level failure,
            # never assumed to be an access block.
            raise
        return await _recover_or_raise(detection, exc)
    finally:
        page.remove_listener("response", _capture)


async def _notify_login_blocked(job_id: str, message: str) -> None:
    """Headless dead-end in the credential login flow: no live browser here
    to hand off to, so create + notify an out-of-band AUTHENTICATION_REQUIRED
    challenge (visible in the Action Center / popup, resolved by running
    ``python -m app.platforms.twitter.auth`` once with a visible browser)
    instead of just raising straight to a plain ScrapingError with no
    Action Center entry at all -- mirrors every other platform's
    notify_only handoff (see amazon/alibaba/samsung engine.py). Always
    raises: captcha_manager.handle_challenge(headless=True) never returns
    normally."""
    try:
        await captcha_manager.handle_challenge(
            platform="twitter", job_id=job_id, checkpoint_kind="login_challenge",
            headless=True, notify_only=True,
        )
    except CaptchaUnresolvedError as unresolved:
        raise ScrapingError(message) from unresolved


async def is_logged_in(page: Page, ctx: BrowserContext | None = None) -> bool:
    url = (page.url or "").lower()
    if "/i/flow/login" in url or "/login" in url:
        return False
    if ctx is not None and await has_auth_cookies(ctx):
        try:
            marker = await page.locator(
                '[data-testid="SideNav_AccountSwitcher_Button"], '
                '[data-testid="AppTabBar_Home_Link"]'
            ).count()
            if marker > 0:
                return True
        except Exception:
            pass
        # If auth_token cookie exists and we are not on a login redirect, treat as authenticated.
        return "/i/flow/" not in url
    return False


async def _start_login_flow(
    page: Page,
    ctx: BrowserContext,
    *,
    base_url: str,
    switch_account: bool,
) -> bool:
    if switch_account:
        await ctx.clear_cookies()
    elif await has_auth_cookies(ctx, base_url):
        await page.goto(f"{base_url.rstrip('/')}/home", wait_until="domcontentloaded")
        await page.wait_for_timeout(1500)
        if await is_logged_in(page, ctx):
            return False

    await page.goto(f"{base_url.rstrip('/')}/i/flow/login", wait_until="domcontentloaded")
    return True


async def _wait_for_manual_auth(
    page: Page,
    ctx: BrowserContext,
    *,
    timeout_seconds: int,
    reason: str,
    should_stop: StopCheck = None,
) -> bool:
    _log.warning(
        "event=twitter_manual_auth_wait reason=%s timeout_s=%d "
        "message=Complete dummy account sign-in/verification in the browser window",
        reason,
        timeout_seconds,
    )
    deadline = asyncio.get_event_loop().time() + max(timeout_seconds, 10)
    while asyncio.get_event_loop().time() < deadline:
        if await is_logged_in(page, ctx):
            _log.info("event=twitter_manual_auth_success")
            return True
        if should_stop is not None and await should_stop():
            # Cooperative cancellation: a cancelled job must not sit here
            # for the rest of captcha_wait_seconds.
            _log.info("event=twitter_manual_auth_cancelled reason=%s", reason)
            raise JobCancelledError("job cancelled while waiting for X sign-in")
        await asyncio.sleep(2.0)
    return False


async def _manual_auth_via_captcha_manager(
    page: Page, ctx: BrowserContext, *, job_id: str, timeout_seconds: int, reason: str,
    should_stop: StopCheck = None,
) -> bool:
    """Replaces a direct ``_wait_for_manual_auth`` call at every in-job call
    site (login flow, post-password unresolved state, no active session) so
    these hand off through the same centralized pause/notify/verify path as
    every other platform, instead of their own bespoke poll loop. Only ever
    called from the already-"not headless" branches at those call sites, so
    headless is always False here. ``_wait_for_manual_auth`` itself is kept
    for ``_interactive_setup`` (the standalone `python -m
    app.platforms.twitter.auth` one-time dummy-account setup tool), which
    runs outside any job/job_id context. ``should_stop`` (the orchestrator's
    cooperative-cancellation check) is forwarded alongside ``job_id`` rather
    than replaced by it -- captcha_manager already checks job_id's own
    cross-process cancellation flag, but an engine-supplied should_stop is
    still honoured on top of that, since it can legitimately differ (e.g. a
    narrower or earlier-firing condition)."""
    async def _clear_check() -> bool:
        return await is_logged_in(page, ctx)

    try:
        await captcha_manager.handle_challenge(
            platform="twitter", job_id=job_id, checkpoint_kind=reason,
            headless=False, wait_for_clear=_clear_check, wait_seconds=timeout_seconds,
            cancel_requested=should_stop,
        )
    except CaptchaUnresolvedError as exc:
        _log.warning("event=twitter_manual_auth_failed reason=%s error=%s", reason, exc)
        return False
    return True


async def _click_step_submit(page: Page, *, timeout_ms: int = 15_000) -> bool:
    """Submits the current step of X's onboarding/login flow (the "jf-"
    prefixed React app behind /i/flow/login as of late 2026) by clicking its
    native ``<button type="submit">``, instead of pressing Enter in the
    focused field. Pressing Enter -- what every step here used to do --
    silently does nothing on this flow: the field stays focused, filled, and
    the page never advances, which looked exactly like "the login flow
    doesn't progress" (an indistinguishable symptom from a genuine rejected
    login). X also renders TWO copies of each step's submit button (and of
    "Use password"-style links) at once, one hidden (``display:none``, an
    off-viewport zero-size ancestor -- a leftover from its step/variant
    switcher, not this step's actual control) and one visible -- clicking
    ``.first`` in document order can land on the hidden one and silently
    no-op. Polls briefly since the duplicate can still be mid-render for the
    first second or so after a fill(). Returns False (never raises) if no
    visible, enabled submit button is found within ``timeout_ms`` -- the
    caller falls back to the old Enter-based submit for any older/different
    flow variant that might still rely on it."""
    deadline = asyncio.get_event_loop().time() + (timeout_ms / 1000)
    buttons = page.locator('button[type="submit"]')
    while asyncio.get_event_loop().time() < deadline:
        try:
            count = await buttons.count()
        except Exception:
            count = 0
        for i in range(count):
            candidate = buttons.nth(i)
            try:
                if await candidate.is_visible() and await candidate.is_enabled():
                    await candidate.click(timeout=2000)
                    return True
            except Exception:
                continue
        await asyncio.sleep(0.3)
    return False


async def _confirmation_value(page: Page, *, username: str, email: str | None) -> str:
    """X's account-confirmation interstitial states on-screen which identifier
    it wants (e.g. "Username" vs "Phone or email") -- read that text and
    match the value to it instead of always preferring one configured
    identifier, which sends the wrong value whenever the screen asks for the
    other one and X just re-shows the same screen. Defaults to username: X
    always accepts it here even when its generic copy doesn't name either
    identifier explicitly."""
    try:
        text = (await page.inner_text("body"))[:800].lower()
    except Exception:
        text = ""
    if "username" in text:
        return username
    if email and ("email" in text or "e-mail" in text or "phone" in text):
        return email
    return username


async def login_with_credentials(
    ctx: BrowserContext,
    page: Page,
    *,
    base_url: str,
    username: str,
    password: str,
    email: str | None = None,
    headless: bool = True,
    captcha_wait_seconds: int = 300,
    should_stop: StopCheck = None,
    job_id: str = "",
) -> bool:
    """Sign into X using dummy account credentials on `/i/flow/login`."""
    login_url = f"{base_url.rstrip('/')}/i/flow/login"
    _log.info("event=twitter_credential_login_start username=%s", username)
    await _goto_classifying_blocks(page, login_url, job_id=job_id, headless=headless)
    await page.wait_for_timeout(2000)

    # `:not([inert])` here too -- see the password field below for why: a
    # stale, non-interactive copy of a previous step's input can otherwise be
    # the one this ``.first`` picks.
    user_input = page.locator(
        'input[name="username_or_email"]:not([inert]), input[autocomplete="username"]:not([inert]), '
        'input[name="text"]:not([inert])'
    ).first
    await user_input.wait_for(state="visible", timeout=20_000)
    await user_input.fill(username)
    if not await _click_step_submit(page):
        await user_input.press("Enter")  # older/different flow variant
    await page.wait_for_timeout(2000)

    # X sometimes prompts for identity confirmation before password -- and
    # the prompt explicitly states which identifier it wants (its own
    # on-screen label: "Username", "Phone or email", ...). Guessing wrong
    # (e.g. always sending email when TWITTER_EMAIL is set, even on a screen
    # that says "Username") gets the exact same screen shown again instead
    # of the password step, which looks like the login flow silently never
    # progressing. Loop a few times since X can chain more than one such
    # screen (e.g. username confirmation, then a separate phone/email one).
    # ``challenge_response`` is the current flow's field name; the old
    # ``ocfEnterTextTextInput`` testid is kept as a fallback in case an
    # older/different flow variant is served instead.
    challenge_selector = (
        'input[name="challenge_response"]:not([inert]), '
        'input[data-testid="ocfEnterTextTextInput"]:not([inert])'
    )
    for _ in range(3):
        challenge_input = page.locator(challenge_selector).first
        try:
            if not await challenge_input.is_visible(timeout=4000):
                break
        except Exception:
            break
        confirm_value = await _confirmation_value(page, username=username, email=email)
        await challenge_input.fill(confirm_value)
        if not await _click_step_submit(page):
            await challenge_input.press("Enter")
        await page.wait_for_timeout(2000)
        try:
            body_now = await page.inner_text("body")
        except Exception:
            body_now = ""
        if "incorrect answer" in body_now.lower():
            # Confirmed wrong (not just "not yet progressed") -- the
            # configured identifier doesn't satisfy this specific challenge
            # (e.g. X wants the real @handle but only a login e-mail is
            # configured). Retrying the same value twice more wastes time
            # for a guaranteed-identical rejection; stop here and let the
            # password-field wait below time out into the existing
            # unresolved-login handoff instead.
            _log.warning("event=twitter_confirmation_challenge_rejected value_source=%r",
                         "username" if confirm_value == username else "email")
            break

    # `:not([inert])` matters here -- X's SPA router leaves a stale copy of
    # the previous step's DOM around (marked `inert`, non-interactive) during
    # a screen transition, and the unqualified selector could match that
    # leftover node instead of the real, active password field. An `inert`
    # element still reports as CSS-"visible" (inert only blocks interaction,
    # not rendering), so `wait_for(state="visible")` below was passing on the
    # wrong element, and `fill()` then hung for the full timeout against an
    # element that can never become fillable.
    pass_input = page.locator(
        'input[name="password"]:not([inert]), input[autocomplete="current-password"]:not([inert])'
    ).first
    try:
        await pass_input.wait_for(state="visible", timeout=15_000)
        await pass_input.fill(password, timeout=15_000)
        if not await _click_step_submit(page):
            await pass_input.press("Enter")
    except Exception:
        # Either the password field never showed up (X rejected/interrupted
        # the flow at the identifier step) or it showed up but genuinely
        # could not be filled (e.g. still inert behind an overlay this
        # selector didn't anticipate) -- both are the same situation from
        # here: automation cannot proceed on this screen. In headed mode,
        # this is never treated as a hard failure: stay on this exact page
        # and hand off to whoever is sitting at the browser, since a human
        # typing with their own keyboard does not hit the automation
        # rejection a scripted fill()/type() does. Only headless mode (no one
        # to hand off to) is a real failure.
        if headless:
            body = ""
            try:
                body = await page.inner_text("body")
            except Exception:
                pass
            await _notify_login_blocked(
                job_id,
                "Twitter login did not reach a fillable password step in headless mode "
                f"(page said: {body[:200]!r}). Resolve from CAPTCHA & Access, then the job "
                "will retry automatically -- or run `python -m app.platforms.twitter.auth` "
                "to complete dummy account sign-in once in the persistent profile.",
            )
        return await _manual_auth_via_captcha_manager(
            page, ctx, job_id=job_id, timeout_seconds=captcha_wait_seconds, reason="login_challenge",
            should_stop=should_stop,
        )

    await page.wait_for_timeout(3500)

    if await is_logged_in(page, ctx):
        _log.info("event=twitter_credential_login_success")
        return True

    # Password submitted but not obviously logged in yet: could be a
    # recognized challenge/OTP prompt, or something the regex above doesn't
    # cover -- either way, in headed mode this is handed off in place rather
    # than silently failing (which previously caused the caller's own
    # fallback to re-navigate to a blank login page, discarding this
    # progress and looking like nothing had happened at all). In headless
    # mode there is no one to hand off to, so this always notifies (Action
    # Center / popup) rather than silently returning False up to the
    # caller's own generic "no authenticated session" failure, which had no
    # notification of its own either.
    if headless:
        body = ""
        try:
            body = await page.inner_text("body")
        except Exception:
            pass
        detail = (
            "requires interactive verification (CAPTCHA/OTP)"
            if _CHALLENGE_RE.search(body) or "/account/access" in (page.url or "").lower()
            else f"did not complete (page said: {body[:200]!r})"
        )
        await _notify_login_blocked(
            job_id,
            f"Twitter dummy account login {detail} in headless mode. Resolve from CAPTCHA & "
            "Access, then the job will retry automatically -- or run "
            "`python -m app.platforms.twitter.auth` with a visible browser to sign in once.",
        )
    return await _manual_auth_via_captcha_manager(
        page, ctx, job_id=job_id, timeout_seconds=captcha_wait_seconds, reason="post_password_unresolved",
        should_stop=should_stop,
    )


async def ensure_authenticated(
    ctx: BrowserContext,
    page: Page,
    *,
    base_url: str = "https://x.com",
    username: str | None = None,
    password: str | None = None,
    email: str | None = None,
    auth_token: str | None = None,
    ct0: str | None = None,
    headless: bool = True,
    captcha_wait_seconds: int = 300,
    should_stop: StopCheck = None,
    job_id: str = "",
) -> bool:
    """Ensure the browser context has an authenticated dummy Twitter session."""
    if auth_token and ct0:
        await inject_session_cookies(ctx, auth_token=auth_token, ct0=ct0)

    if await has_auth_cookies(ctx, base_url):
        try:
            await _goto_classifying_blocks(
                page, f"{base_url.rstrip('/')}/home", job_id=job_id, headless=headless,
            )
            await page.wait_for_timeout(2000)
            if await is_logged_in(page, ctx):
                _log.info("event=twitter_session_reused")
                return True
        except CaptchaUnresolvedError:
            # Confirmed, unrecoverable access restriction on /home itself --
            # falling through to a credential login would just hit the exact
            # same restriction on /i/flow/login (both routes 403 identically
            # against automated navigation); never make that unnecessary
            # second call.
            raise
        except Exception as exc:
            _log.warning("event=twitter_session_check_failed error=%s", exc)

    if username and password:
        # In headed mode, login_with_credentials already hands off to a full
        # manual wait in place for any state it cannot resolve itself, so a
        # False here means that wait already ran its course -- re-navigating
        # to a fresh login page and waiting again would only discard
        # whatever state the browser is in and double the wait for nothing.
        return await login_with_credentials(
            ctx,
            page,
            base_url=base_url,
            username=username,
            password=password,
            email=email,
            headless=headless,
            captcha_wait_seconds=captcha_wait_seconds,
            should_stop=should_stop,
            job_id=job_id,
        )

    if not headless:
        await page.goto(f"{base_url.rstrip('/')}/i/flow/login", wait_until="domcontentloaded")
        return await _manual_auth_via_captcha_manager(
            page, ctx, job_id=job_id, timeout_seconds=captcha_wait_seconds, reason="no_active_session",
            should_stop=should_stop,
        )

    _log.warning("event=twitter_unauthenticated_headless")
    await _notify_login_blocked(
        job_id,
        "Twitter/X requires an authenticated browser session and no dummy-account credentials "
        "are configured. Resolve from CAPTCHA & Access, then the job will retry automatically "
        "-- or run `python -m app.platforms.twitter.auth` once with a visible browser.",
    )
    return False  # unreachable: _notify_login_blocked always raises


async def _interactive_setup(*, signup: bool = False, switch_account: bool = False) -> None:
    profile_dir = settings.twitter_profile_dir or settings.profile_for("twitter")
    base_url = settings.twitter_base_url.rstrip("/")
    target = f"{base_url}/i/flow/signup" if signup else f"{base_url}/i/flow/login"
    launch_args = ["--disable-blink-features=AutomationControlled", "--start-maximized"]

    async with async_playwright() as pw:
        async def _do_launch():
            return await pw.chromium.launch_persistent_context(
                profile_dir,
                channel=settings.browser_channel,
                chromium_sandbox=True,
                headless=False,
                args=launch_args,
                viewport={"width": 1440, "height": 900},
            )

        ctx = await with_chrome_fallback(
            _do_launch,
            platform="twitter",
            pw=pw,
            profile_dir=profile_dir,
            headless=False,
            viewport={"width": 1440, "height": 900},
            extra_args=launch_args,
        )
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            login_started = await _start_login_flow(
                page,
                ctx,
                base_url=base_url,
                switch_account=switch_account,
            )
            if not login_started:
                print(
                    "This profile is already signed in. To sign in with a different account, "
                    "rerun with --switch-account."
                )
                return
            if signup:
                await page.goto(target, wait_until="domcontentloaded")
            print(
                f"Opened {target} in persistent profile '{profile_dir}'.\n"
                "Sign into your Twitter/X account in the browser window.\n"
                f"Waiting up to {settings.captcha_wait_seconds}s for authentication..."
            )
            ok = await _wait_for_manual_auth(
                page, ctx, timeout_seconds=settings.captcha_wait_seconds, reason="cli_setup"
            )
            print("Session saved!" if ok else "Timed out waiting for login.")
        finally:
            await ctx.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Setup persistent dummy Twitter/X browser session.")
    parser.add_argument("--signup", action="store_true", help="Open X account signup flow instead of login.")
    parser.add_argument(
        "--switch-account",
        action="store_true",
        help="Clear cookies in the dedicated Twitter profile and sign in as a different account.",
    )
    args = parser.parse_args()
    asyncio.run(_interactive_setup(signup=args.signup, switch_account=args.switch_account))
