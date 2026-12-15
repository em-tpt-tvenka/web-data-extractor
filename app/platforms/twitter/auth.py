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

from app.core.config import settings
from app.core.exceptions import JobCancelledError, ScrapingError
from app.core.logging import get_logger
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
) -> bool:
    """Sign into X using dummy account credentials on `/i/flow/login`."""
    login_url = f"{base_url.rstrip('/')}/i/flow/login"
    _log.info("event=twitter_credential_login_start username=%s", username)
    await page.goto(login_url, wait_until="domcontentloaded")
    await page.wait_for_timeout(2000)

    user_input = page.locator(
        'input[name="username_or_email"], input[autocomplete="username"], input[name="text"]'
    ).first
    await user_input.wait_for(state="visible", timeout=20_000)
    await user_input.fill(username)
    await user_input.press("Enter")
    await page.wait_for_timeout(2000)

    # X sometimes prompts for email/phone confirmation before password.
    challenge_input = page.locator('input[data-testid="ocfEnterTextTextInput"]').first
    try:
        if await challenge_input.is_visible(timeout=2500):
            confirm_value = (email or username).strip()
            await challenge_input.fill(confirm_value)
            await challenge_input.press("Enter")
            await page.wait_for_timeout(2000)
    except Exception:
        pass

    pass_input = page.locator('input[name="password"], input[autocomplete="current-password"]').first
    try:
        await pass_input.wait_for(state="visible", timeout=15_000)
    except Exception:
        # The password field never showed up -- X rejected/interrupted the
        # flow at the identifier step (known rejection text, an unrecognized
        # verification step, or anything else). In headed mode, this is never
        # treated as a hard failure: stay on this exact page and hand off to
        # whoever is sitting at the browser, since a human typing with their
        # own keyboard does not hit the automation rejection a scripted
        # fill()/type() does. Only headless mode (no one to hand off to) is a
        # real failure.
        if headless:
            body = ""
            try:
                body = await page.inner_text("body")
            except Exception:
                pass
            raise ScrapingError(
                "Twitter login did not reach the password step in headless mode "
                f"(page said: {body[:200]!r}). Re-run with browser_headless=false or run "
                "`python -m app.platforms.twitter.auth` to complete dummy account sign-in "
                "once in the persistent profile."
            )
        return await _wait_for_manual_auth(
            page, ctx, timeout_seconds=captcha_wait_seconds, reason="login_challenge",
            should_stop=should_stop,
        )

    await pass_input.fill(password)
    await pass_input.press("Enter")
    await page.wait_for_timeout(3500)

    if await is_logged_in(page, ctx):
        _log.info("event=twitter_credential_login_success")
        return True

    # Password submitted but not obviously logged in yet: could be a
    # recognized challenge/OTP prompt, or something the regex above doesn't
    # cover -- either way, in headed mode this is handed off in place rather
    # than silently failing (which previously caused the caller's own
    # fallback to re-navigate to a blank login page, discarding this
    # progress and looking like nothing had happened at all).
    if headless:
        body = ""
        try:
            body = await page.inner_text("body")
        except Exception:
            pass
        if _CHALLENGE_RE.search(body) or "/account/access" in (page.url or "").lower():
            raise ScrapingError(
                "Twitter dummy account requires interactive verification/CAPTCHA/OTP. "
                "Run `python -m app.platforms.twitter.auth` with a visible browser to sign in once."
            )
        return False
    return await _wait_for_manual_auth(
        page, ctx, timeout_seconds=captcha_wait_seconds, reason="post_password_unresolved",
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
) -> bool:
    """Ensure the browser context has an authenticated dummy Twitter session."""
    if auth_token and ct0:
        await inject_session_cookies(ctx, auth_token=auth_token, ct0=ct0)

    if await has_auth_cookies(ctx, base_url):
        try:
            await page.goto(f"{base_url.rstrip('/')}/home", wait_until="domcontentloaded")
            await page.wait_for_timeout(2000)
            if await is_logged_in(page, ctx):
                _log.info("event=twitter_session_reused")
                return True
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
        )

    if not headless:
        await page.goto(f"{base_url.rstrip('/')}/i/flow/login", wait_until="domcontentloaded")
        return await _wait_for_manual_auth(
            page, ctx, timeout_seconds=captcha_wait_seconds, reason="no_active_session",
            should_stop=should_stop,
        )

    _log.warning("event=twitter_unauthenticated_headless")
    return False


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
