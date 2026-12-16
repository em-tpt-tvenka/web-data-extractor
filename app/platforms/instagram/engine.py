"""Instagram browser engine.

Runs in a persistent, logged-in Chrome profile (``profile_base_dir/instagram``).
Post data is taken from Instagram's own JSON responses (``/api/v1/...`` and
``/graphql/query``) captured while pages load, with the page's embedded
``<script type="application/json">`` blobs as a fallback, rather than from the
DOM, whose class names change constantly.

Flow: ensure logged in -> discover shortcodes on hashtag / profile pages ->
visit posts in order until ``max_posts`` posts pass the adapter's ``keep``
filter (so strict filters fetch more candidates instead of returning fewer
results) -> optionally load comments and the author's profile.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import quote, urlsplit

from playwright.async_api import Page, async_playwright

from app.captcha.manager import CaptchaUnresolvedError, captcha_manager
from app.core.logging import get_logger
from app.platforms import net_routing
from app.platforms.browser import random_user_agent
from app.platforms.instagram import parsing

_log = get_logger("instagram.engine")

BASE = parsing.BASE_URL
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
# Public id of Instagram's own web client; its XHRs send it on every API call.
_IG_APP_ID = "936619743392459"
# Waits before each retry of a failed comments request, in multiples of
# min_delay_seconds (3s default -> 6, 15, 30, 60, 120s): Instagram throttles
# bursts with 429 / "please wait a few minutes" for up to minutes.
_COMMENT_RETRY_FACTORS = (2, 5, 10, 20, 40)
# Statuses meaning the resource is gone or the request is wrong: retrying
# cannot help, so these fail at once (M3).
_NO_RETRY_STATUSES = {400, 404, 410}
# Accepted operational risk (audit L3): unofficial web endpoints plus this
# fingerprint masking can break whenever Instagram tightens detection; there is
# no official-API fallback.
_STEALTH = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
window.chrome = { runtime: {} };
"""
_RATE_LIMIT_RE = re.compile(r"please wait a few minutes|try again later|we restrict certain activity", re.I)
_SHORTCODE_RE = re.compile(r"/(?:p|reel|reels|tv)/([A-Za-z0-9_-]{5,})")
_MEDIA_COMMENTS_RE = re.compile(r"/api/v1/media/(\d+)(?:_\d+)?/comments")

_JS_POST_LINKS = r"""
() => Array.from(document.querySelectorAll('a[href*="/p/"], a[href*="/reel/"]'))
          .map(a => a.getAttribute('href') || '')
"""
_JS_JSON_SCRIPTS = r"""
() => Array.from(document.querySelectorAll('script[type="application/json"]'))
          .map(s => s.textContent || '').filter(t => t.length > 200 &&
               (t.includes('shortcode') || t.includes('"code"') || t.includes('comment')))
"""
# The comment list sits in its own scroller, so every scrollable panel needs scrolling.
_JS_MORE_COMMENTS = r"""
() => {
  let clicked = 0;
  for (const el of document.querySelectorAll('button, div[role="button"], span[role="button"]')) {
    const label = ((el.getAttribute('aria-label') || '') + ' ' + (el.innerText || '')).toLowerCase();
    if (/load more comments|view all \d* ?comments|view more comments|more comments|hidden comments/.test(label)) {
      try { el.click(); clicked++; } catch (e) {}
    }
  }
  for (const el of document.querySelectorAll('ul, div')) {
    const s = getComputedStyle(el);
    if ((s.overflowY === 'auto' || s.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 20) {
      el.scrollTop = el.scrollHeight;
    }
  }
  window.scrollBy(0, 600);
  return clicked;
}
"""
# Comments Instagram's filter folds away until the viewer presses "View hidden
# comments". Returns what changed so the caller can tell when the list stops
# growing; the comments themselves arrive through the captured responses.
_JS_HIDDEN_COMMENTS = r"""
() => {
  let clicked = 0, hidden = 0;
  for (const el of document.querySelectorAll('button, div[role="button"], span[role="button"], a[role="link"], span')) {
    const label = ((el.getAttribute('aria-label') || '') + ' ' + (el.innerText || '')).trim().toLowerCase();
    if (label.length > 60 || el.dataset.scraperClicked) continue;
    if (/hidden comments|comments? from facebook/.test(label)) {
      // Pressed once: the link stays on the page and would be pressed forever.
      el.dataset.scraperClicked = '1';
      try { el.click(); clicked++; hidden++; } catch (e) {}
    } else if (/^(load more comments|view all \d* ?comments|view more comments)$/.test(label)
               || el.getAttribute('aria-label') === 'Load more comments') {
      try { el.click(); clicked++; } catch (e) {}
    }
  }
  // The comment panel: the scrollable element holding the most list items.
  let best = null, bestItems = 0;
  for (const el of document.querySelectorAll('ul, div, section')) {
    const s = getComputedStyle(el);
    if (!(s.overflowY === 'auto' || s.overflowY === 'scroll') || el.scrollHeight <= el.clientHeight + 20) continue;
    const items = el.querySelectorAll('li, ul > div, span[dir="auto"]').length;
    if (items > bestItems) { best = el; bestItems = items; }
  }
  if (!best) return {clicked, hidden, found: false, items: 0, x: 0, y: 0};
  best.scrollTop = best.scrollHeight;
  const r = best.getBoundingClientRect();
  return {clicked, hidden, found: true, items: bestItems,
          x: r.left + r.width / 2, y: r.top + Math.min(r.height / 2, 300)};
}
"""
_JS_PROFILE_META = r"""
() => {
  const get = (sel) => { const el = document.querySelector(sel); return el ? el.getAttribute('content') : null; };
  const header = document.querySelector('header');
  return {
    description: get('meta[property="og:description"]') || get('meta[name="description"]'),
    title: get('meta[property="og:title"]') || document.title,
    verified: !!(header && header.querySelector('svg[aria-label="Verified"]')),
    header_text: header ? header.innerText.slice(0, 1500) : null,
    links: header ? Array.from(header.querySelectorAll('a[href^="http"]')).map(a => a.href).slice(0, 5) : [],
  };
}
"""
_JS_DISMISS = r"""
() => {
  for (const el of document.querySelectorAll('button, div[role="button"]')) {
    const t = (el.innerText || '').trim().toLowerCase();
    if (t === 'not now' || t === 'allow all cookies' || t === 'only allow essential cookies'
        || t === 'decline optional cookies') { try { el.click(); } catch (e) {} }
  }
}
"""
_JS_FETCH_JSON = r"""
async ([url, appId]) => {
  try {
    const r = await fetch(url, {credentials: 'include',
                                headers: {'x-ig-app-id': appId, 'x-requested-with': 'XMLHttpRequest'}});
    if (!r.ok) return {__status: r.status};
    return await r.json();
  } catch (e) { return {__error: String(e)}; }
}
"""


def _mask(value: str | None) -> str:
    """Account name for logs: first two characters only (L1)."""
    return f"{value[:2]}***" if value else "-"


class LoginRequired(RuntimeError):
    pass


# Wording matched by orchestrator.engine._NON_RETRYABLE_MARKERS: a window the
# user closed must not be reopened by an automatic retry.
BROWSER_CLOSED_MESSAGE = ("the browser window was closed during the run; "
                          "leave it open (minimizing is fine) while a job runs")


# Instagram security pages that replace every page until the account owner
# acts. "fixable": the owner can complete it in the browser (verify a code,
# replace a risky email, log in again). "fatal": nothing to complete -- the
# account itself is suspended/disabled. A checkpointed account still has its
# sessionid cookie, so these are only visible from the page URL.
_CHECKPOINTS_FATAL = {
    "/accounts/suspended": "suspended",
    "/accounts/disabled": "disabled",
}
_CHECKPOINTS_FIXABLE = {
    "/accounts/update_risky_contactpoint": "asks to replace the account's email (\"Your email may not be secure\")",
    "/accounts/confirm_email": "asks to confirm the account's email",
    "/challenge": "asks to verify the account (security challenge)",
    "/checkpoint": "asks to verify the account (security checkpoint)",
    "/auth_platform/": "asks for a verification code",
    "/accounts/login": "asks to log in again",
}
# Wording matched by orchestrator.engine._NON_RETRYABLE_MARKERS: retrying would
# just land on the same checkpoint again.
CHECKPOINT_MARKER = "account checkpoint"


def checkpoint_kind(url: str) -> tuple[str, str] | None:
    """("fatal"|"fixable", description) when ``url`` is an Instagram account
    checkpoint page, else None."""
    path = urlsplit(url or "").path
    for prefix, label in _CHECKPOINTS_FATAL.items():
        if path.startswith(prefix):
            return "fatal", label
    for prefix, label in _CHECKPOINTS_FIXABLE.items():
        if path.startswith(prefix):
            return "fixable", label
    return None


def _is_browser_closed(exc: BaseException) -> bool:
    """Playwright's TargetClosedError (private class, so matched by name), or
    any error saying the page/context/browser has been closed."""
    return (exc.__class__.__name__ == "TargetClosedError"
            or "has been closed" in str(exc))


class RateLimited(RuntimeError):
    pass


# max_posts <= 0 ("unlimited") can't scale a candidate limit by multiplying,
# since that would yield 0; this sentinel stands in for "no cap" instead.
_UNCAPPED_CANDIDATE_LIMIT = 10_000


@dataclass
class EngineConfig:
    hashtags: list[str] = field(default_factory=list)
    profiles: list[str] = field(default_factory=list)
    max_posts: int = 20
    max_pages: int = 1
    sort_by: str = "relevance"
    include_comments: bool = True
    max_comments: int | None = None  # None = all comments
    # Runaway guard only (~15 comments per page = 150k comments); paging
    # normally ends when Instagram has no next page.
    max_comment_pages: int = 10_000
    # Wall-clock budget for one post's comments + replies (None = no limit).
    max_comment_fetch_seconds: float | None = 1800
    fetch_profiles: bool = True
    # Adapter filter: returns None to keep a post, or a short rejection reason.
    keep: Callable[[dict], str | None] | None = None
    # Second filter, after comments/profile are loaded (content type needs the
    # author's followers, sentiment needs the text): None keeps the post.
    keep_final: Callable[[dict], str | None] | None = None
    # Candidates visited at most = max_posts * this (bounds runtime on strict filters).
    candidate_factor: int = 4
    headless: bool = False
    browser_channel: str = "msedge||chrome"
    chrome_profile_dir: str | None = None
    nav_timeout_ms: int = 90_000
    captcha_wait_seconds: int = 300
    min_delay_seconds: float = 3.0
    max_delay_seconds: float = 7.0
    username: str | None = None
    password: str | None = None
    session_id: str | None = None
    debug_dir: str | None = None
    # The orchestrator's job_id, so a CAPTCHA/checkpoint pause is attributable
    # to a job in app/captcha/'s operator-facing challenge list.
    job_id: str = ""


class InstagramEngine:
    def __init__(self, cfg: EngineConfig) -> None:
        self.cfg = cfg
        self.posts: dict[str, dict] = {}          # shortcode -> merged post model
        self.profiles: dict[str, dict] = {}       # username(lower) -> profile
        self.candidates: list[tuple[str, str]] = []  # (shortcode, source) in discovery order
        self._seen_candidates: set[str] = set()
        self._post_id_to_code: dict[str, str] = {}
        self._current: str | None = None          # shortcode whose page is open
        self.pages_processed = 0
        self.posts_visited = 0
        self.rejected: dict[str, int] = {}
        self.failures: list[dict] = []
        self.aborted: str | None = None
        self._kept: list[dict] = []  # posts kept so far (survives an aborted run)
        self.sources_scanned: dict[str, int] = {}
        self._last_fetch_status = None  # HTTP status / error of the last failed _fetch_json
        self._comment_failures = 0      # comment requests given up on for the current post
        self._comment_deadline: float | None = None  # loop time when comment fetching must stop
        self._comments_truncated: str | None = None
        self._pending: set[asyncio.Future] = set()   # response handlers still running
        self._watch_comment_urls = False  # log comment request URLs (hidden-comments step)

    # ── public ──────────────────────────────────────────────────────────

    async def run(self) -> list[dict]:
        cfg = self.cfg
        _log.info("event=engine_start hashtags=%s profiles=%s max_posts=%d max_pages=%d headless=%s",
                  cfg.hashtags, cfg.profiles, cfg.max_posts, cfg.max_pages, cfg.headless)
        kept: list[dict] = []
        launch_args = ["--disable-blink-features=AutomationControlled", "--start-maximized"]

        async with async_playwright() as pw:
            async def _on_context(c):
                await c.add_init_script(_STEALTH)

            # Edge keeps its own user agent: a rotated Chrome UA would contradict
            # the Edge client hints (sec-ch-ua) and look more bot-like.
            user_agent = (None if cfg.browser_channel.startswith("msedge")
                          else random_user_agent(UA))
            ctx, browser, route = await net_routing.open_routed_context(
                pw, "instagram", headless=cfg.headless, channel=cfg.browser_channel,
                profile_dir=cfg.chrome_profile_dir, user_agent=user_agent,
                launch_args=launch_args, on_context=_on_context)
            _log.info("event=browser_launched route=%s", route.value)
            ctx.on("response", self._schedule_response)
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            page.set_default_navigation_timeout(cfg.nav_timeout_ms)
            try:
                page = await self._ensure_logged_in(page, ctx)
                await self._discover(page)
                self._prune_to_candidates()
                _log.info("event=discovery_done candidates=%d", len(self.candidates))
                kept = await self._visit_posts(page)
            except Exception as exc:
                # _visit_posts fills self._kept as it goes, so whatever was
                # collected before the run broke is still returned.
                kept = list(self._kept)
                if _is_browser_closed(exc):
                    self.aborted = f"browser_closed: {BROWSER_CLOSED_MESSAGE}"
                    _log.error("event=browser_closed_by_user kept=%d msg=%s",
                               len(kept), BROWSER_CLOSED_MESSAGE)
                elif isinstance(exc, LoginRequired):
                    self.aborted = f"login_required: {exc}"
                    _log.error("event=login_required error=%s", exc)
                elif isinstance(exc, RateLimited):
                    self.aborted = f"rate_limited: {exc}"
                    _log.error("event=rate_limited error=%s", exc)
                else:
                    self.aborted = f"{exc.__class__.__name__}: {str(exc)[:200]}"
                    _log.exception("event=engine_error")
                    await self._save_debug(page, "error")
            finally:
                for closer in (ctx.close, browser.close if browser is not None else None):
                    if closer is None:
                        continue
                    try:
                        await closer()
                    except Exception:
                        pass
                _log.info("event=browser_closed")

        _log.info("event=engine_done kept=%d visited=%d rejected=%s failures=%d aborted=%s",
                  len(kept), self.posts_visited, self.rejected, len(self.failures), self.aborted)
        return kept

    # ── response capture ────────────────────────────────────────────────

    def _schedule_response(self, resp) -> None:
        # The post on screen is read now, when the response arrives: by the
        # time its body is parsed the engine may already have moved on to the
        # next post, and the comments must not be filed under that one (C1).
        task = asyncio.ensure_future(self._on_response(resp, self._current))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _drain_responses(self, timeout: float = 5.0) -> None:
        """Let response handlers still parsing finish before the post on
        screen changes."""
        if self._pending:
            await asyncio.wait(list(self._pending), timeout=timeout)

    async def _on_response(self, resp, current: str | None = None) -> None:
        url = resp.url
        if "instagram.com" not in url or not ("/api/v1/" in url or "/graphql" in url):
            return
        try:
            if "json" not in (resp.headers.get("content-type") or "") and "/graphql" not in url:
                return
            payload = await resp.json()
        except Exception:
            return
        if self._watch_comment_urls and ("comment" in url or "/graphql" in url):
            _log.info("event=page_comment_response url=%s", url[:160])
            # TEMP DEBUG: keep the raw payload to learn how hidden / Facebook comments arrive.
            self._watch_seq = getattr(self, "_watch_seq", 0) + 1
            if self.cfg.debug_dir and self._watch_seq <= 20:
                try:
                    d = Path(self.cfg.debug_dir) / "instagram"
                    d.mkdir(parents=True, exist_ok=True)
                    (d / f"page_response_{current}_{self._watch_seq}.json").write_text(
                        json.dumps({"url": url, "payload": payload}, ensure_ascii=False, indent=1),
                        encoding="utf-8")
                except Exception:
                    pass
        m = _MEDIA_COMMENTS_RE.search(url)
        target = self._post_id_to_code.get(m.group(1)) if m else None
        self.ingest(payload, comment_target=target or self._media_of_comments(payload) or current,
                    use_current=False)

    def _media_of_comments(self, payload) -> str | None:
        """Shortcode of the post a comments payload names itself (comments
        carry ``media_id``), if that post is known."""
        for c in parsing.iter_comments(payload):
            media_id = str(c.get("media_id") or "").split("_")[0]
            if media_id and media_id in self._post_id_to_code:
                return self._post_id_to_code[media_id]
        return None

    def ingest(self, payload, comment_target: str | None = None, use_current: bool = True) -> int:
        """Merge posts, profiles and comments found in one JSON payload.
        Returns the number of posts seen."""
        n = 0
        for raw in parsing.iter_media(payload):
            post = parsing.parse_media_item(raw)
            code = post.get("shortcode")
            if not code:
                continue
            n += 1
            if code in self.posts:
                parsing.merge_post(self.posts[code], post)
            else:
                self.posts[code] = post
            if post.get("post_id"):
                self._post_id_to_code[post["post_id"]] = code
        for prof in parsing.iter_profiles(payload):
            if prof.get("username"):
                key = prof["username"].lower()
                self.profiles[key] = {**self.profiles.get(key, {}), **{k: v for k, v in prof.items()
                                                                     if v not in (None, [], "")}}
        if n == 0:  # a comments-only payload belongs to the post on screen
            target = comment_target or (self._current if use_current else None)
            if target and target in self.posts:
                comments = [parsing.parse_comment(c) for c in parsing.iter_comments(payload)]
                if comments:
                    post = self.posts[target]
                    post["comments"] = parsing.merge_comments(post.get("comments") or [], comments)
        return n

    # ── login ───────────────────────────────────────────────────────────

    async def _logged_in(self, ctx) -> bool:
        try:
            return any(c["name"] == "sessionid" and c.get("value") for c in await ctx.cookies(BASE))
        except Exception:
            return False

    async def _ensure_logged_in(self, page: Page, ctx) -> Page:
        """Return a live, logged-in page (the original one, or a fresh tab if
        the user closed it while logging in)."""
        cfg = self.cfg
        await self._goto(page, f"{BASE}/")
        await self._dismiss(page)
        # A checkpointed account keeps its sessionid cookie, so "logged in" is
        # only true once the home page is not a checkpoint (_check_blocked).
        if await self._logged_in(ctx):
            _log.info("event=session_ok")
            await self._check_blocked(page)
            return page
        if cfg.session_id and await self._login_with_session_cookie(page, ctx):
            await self._check_blocked(page)
            return page
        if cfg.username and cfg.password:
            _log.info("event=login_attempt user=%s", _mask(cfg.username))
            await self._goto(page, f"{BASE}/accounts/login/")
            await self._dismiss(page)
            try:
                user_box = page.locator(
                    'input[name="username"], input[name="email"], input[autocomplete="username"], '
                    'input[aria-label*="username" i], input[aria-label*="email" i]').first
                pass_box = page.locator(
                    'input[name="password"], input[name="pass"], input[type="password"]').first
                await user_box.wait_for(state="visible", timeout=25_000)
                # Type like a person (some builds ignore programmatic fill()).
                await user_box.click()
                await user_box.press_sequentially(cfg.username, delay=random.randint(60, 140))
                await pass_box.click()
                await pass_box.press_sequentially(cfg.password, delay=random.randint(60, 140))
                await page.wait_for_timeout(600)
                submit = page.locator('button[type="submit"], div[role="button"]:has-text("Log in")').first
                try:
                    await submit.click(timeout=8_000)
                except Exception:
                    await pass_box.press("Enter")
                # Wait for the session cookie rather than a fixed sleep.
                for _ in range(15):
                    await asyncio.sleep(2)
                    if await self._logged_in(ctx):
                        break
            except Exception as exc:
                _log.warning("event=login_form_failed error=%s", exc)
                await self._save_debug(page, "login_form")
            try:
                body = (await page.locator("body").inner_text(timeout=4000))[:4000]
            except Exception:
                body = ""
            if re.search(r"password (you entered )?(was|is) incorrect|incorrect password|"
                         r"username you entered doesn.t belong", body, re.I):
                await self._save_debug(page, "login_rejected")
                raise LoginRequired("Instagram rejected the username/password in .env "
                                    "(INSTAGRAM_USERNAME / INSTAGRAM_PASSWORD)")
            await self._dismiss(page)
            if await self._logged_in(ctx):
                _log.info("event=login_ok")
                return page
        if cfg.headless:
            raise LoginRequired("no Instagram session in the browser profile; run once with "
                                "BROWSER_HEADLESS=false and log in, or set INSTAGRAM_USERNAME/PASSWORD")
        _log.warning("event=login_wait seconds=%d msg=log in to Instagram (and finish any 2FA / "
                     "checkpoint) in the opened browser window", cfg.captcha_wait_seconds)
        if checkpoint_kind(page.url) is None:  # already on a login/checkpoint page: stay there
            await self._goto(page, f"{BASE}/accounts/login/")
        # Poll the browser's cookies, not the tab: logging in can replace or
        # close the tab, which must not abort the run.
        waited = 0
        while waited < cfg.captcha_wait_seconds:
            await asyncio.sleep(5)
            waited += 5
            if await self._logged_in(ctx):
                _log.info("event=login_ok waited=%ds", waited)
                await asyncio.sleep(3)
                page = await self._live_page(ctx, page)
                await self._dismiss(page)
                return page
            if page.is_closed():
                if not await self._browser_alive(ctx):
                    raise LoginRequired("the browser window was closed before the login finished")
                page = await self._live_page(ctx, page)
        raise LoginRequired(f"not logged in after waiting {cfg.captcha_wait_seconds}s")

    async def _login_with_session_cookie(self, page: Page, ctx) -> bool:
        """Install the `sessionid` cookie from INSTAGRAM_SESSIONID (copied from
        a browser where the account is logged in) and verify it is accepted."""
        from urllib.parse import unquote
        value = unquote(self.cfg.session_id.strip().strip('"'))
        try:
            await ctx.add_cookies([{
                "name": "sessionid", "value": value, "domain": ".instagram.com", "path": "/",
                "secure": True, "httpOnly": True, "sameSite": "Lax",
                # No expiry: only Instagram knows the session's real lifetime;
                # it is verified right below instead.
            }])
            await self._goto(page, f"{BASE}/")
            await page.wait_for_timeout(4000)
            await self._dismiss(page)
        except Exception as exc:
            _log.warning("event=session_cookie_failed error=%s", exc)
            return False
        # A rejected cookie is dropped by Instagram and the login wall returns.
        if await self._logged_in(ctx) and "/accounts/login" not in page.url:
            _log.info("event=login_ok method=session_cookie")
            return True
        _log.warning("event=session_cookie_rejected msg=INSTAGRAM_SESSIONID is expired or invalid")
        return False

    async def _browser_alive(self, ctx) -> bool:
        try:
            await ctx.cookies(BASE)
            return True
        except Exception:
            return False

    async def _live_page(self, ctx, page: Page) -> Page:
        if not page.is_closed():
            return page
        open_pages = [p for p in ctx.pages if not p.is_closed()]
        if open_pages:
            page = open_pages[-1]
        else:
            page = await ctx.new_page()
            await self._goto(page, f"{BASE}/")
        page.set_default_navigation_timeout(self.cfg.nav_timeout_ms)
        _log.info("event=page_reopened url=%s", page.url[:80])
        return page

    # ── discovery ───────────────────────────────────────────────────────

    def _prune_to_candidates(self) -> None:
        """Forget posts/profiles seen while scanning grids that will not be
        visited, so memory follows max_posts * candidate_factor (L2)."""
        codes = {code for code, _ in self.candidates}
        self.posts = {k: v for k, v in self.posts.items() if k in codes}
        self._post_id_to_code = {k: v for k, v in self._post_id_to_code.items() if v in codes}
        owners = {((p.get("owner") or {}).get("username") or "").lower() for p in self.posts.values()}
        self.profiles = {k: v for k, v in self.profiles.items() if k in owners}

    def _add_candidate(self, code: str, source: str) -> None:
        if code and code not in self._seen_candidates:
            self._seen_candidates.add(code)
            self.candidates.append((code, source))

    async def _discover(self, page: Page) -> None:
        cfg = self.cfg
        # max_posts <= 0 means unlimited: the real cap on candidates scanned is
        # already the scroll-round budget in _scan_grid (cfg.max_pages), so this
        # sentinel just avoids multiplying the limit down to 0.
        limit = _UNCAPPED_CANDIDATE_LIMIT if cfg.max_posts <= 0 else max(cfg.max_posts * cfg.candidate_factor, cfg.max_posts)
        sources = [(f"#{h}", self._hashtag_urls(h)) for h in cfg.hashtags]
        sources += [(f"@{p}", [f"{BASE}/{quote(p)}/"]) for p in cfg.profiles]
        # Interleave sources so every hashtag/profile contributes even when the
        # first one alone could fill the budget.
        per_source = max(1, -(-limit // max(1, len(sources))))
        for label, urls in sources:
            if len(self.candidates) >= limit:
                break
            before = len(self.candidates)
            for url in urls:
                await self._scan_grid(page, url, label, before + per_source)
                if len(self.candidates) - before > 0:
                    break  # first URL variant that yields posts wins
            self.sources_scanned[label] = len(self.candidates) - before
            _log.info("event=source_scanned source=%s candidates=%d", label, self.sources_scanned[label])

    def _hashtag_urls(self, tag: str) -> list[str]:
        tag = quote(tag)
        # The classic tag page; Instagram now often redirects it to keyword search,
        # which is tried next if the first yields nothing.
        return [f"{BASE}/explore/tags/{tag}/", f"{BASE}/explore/search/keyword/?q=%23{tag}"]

    async def _scan_grid(self, page: Page, url: str, label: str, stop_at: int) -> None:
        before_posts = set(self.posts)
        if not await self._goto(page, url):
            return
        await self._check_blocked(page, retry_url=url)
        await self._dismiss(page)
        rounds = max(1, self.cfg.max_pages)
        for _ in range(rounds):
            self.pages_processed += 1
            try:  # wait for the grid instead of a fixed pause (first page after login is slow)
                await page.wait_for_selector('a[href*="/p/"], a[href*="/reel/"]', timeout=12_000)
            except Exception:
                pass
            await page.wait_for_timeout(1500)
            hrefs = await self._eval(page, _JS_POST_LINKS, [])
            for h in hrefs or []:
                m = _SHORTCODE_RE.search(h)
                if m:
                    self._add_candidate(m.group(1), label)
            # Posts that arrived via JSON but are not (yet) rendered as links.
            for code in [c for c in self.posts if c not in before_posts]:
                self._add_candidate(code, label)
            if len(self.candidates) >= stop_at:
                return
            await page.mouse.wheel(0, 4000)
            await self._delay(0.4)

    # ── posts ───────────────────────────────────────────────────────────

    async def _visit_posts(self, page: Page) -> list[dict]:
        cfg = self.cfg
        kept: list[dict] = []
        self._kept = kept  # same list: run() reads it if this loop raises
        for code, source in self.candidates:
            if cfg.max_posts > 0 and len(kept) >= cfg.max_posts:
                break
            self.posts_visited += 1
            try:
                post = await self._load_post(page, code)
            except (LoginRequired, RateLimited):
                raise
            except Exception as exc:
                if _is_browser_closed(exc):
                    raise  # every later post would fail the same way

                self.failures.append({"shortcode": code, "error": f"{exc.__class__.__name__}: {str(exc)[:160]}"})
                _log.error("event=post_failed shortcode=%s error=%s", code, exc)
                continue
            if post is None:
                self.failures.append({"shortcode": code, "error": "post data not found"})
                continue
            post["source_query"] = source
            post["scraped_at"] = datetime.now(timezone.utc).isoformat()
            # Cheap filters run before the extra comment/profile requests.
            reason = cfg.keep(post) if cfg.keep else None
            if reason:
                self.rejected[reason] = self.rejected.get(reason, 0) + 1
                _log.info("event=post_rejected shortcode=%s reason=%s", code, reason)
                continue
            if cfg.include_comments and cfg.max_comments != 0:
                await self._load_comments(page, post)
                if cfg.max_comments is not None:
                    post["comments"] = parsing.limit_comments(post.get("comments") or [],
                                                              cfg.max_comments)
            if cfg.fetch_profiles:
                post["author_profile"] = await self._author_profile(page, post)
            reason = cfg.keep_final(post) if cfg.keep_final else None
            if reason:
                self.rejected[reason] = self.rejected.get(reason, 0) + 1
                _log.info("event=post_rejected shortcode=%s reason=%s", code, reason)
                await self._delay(0.5)
                continue
            post["detail_status"] = "ok"
            kept.append(post)
            _log.info("event=post_done shortcode=%s type=%s likes=%s comments=%d kept=%d/%d",
                      code, post.get("source_type"), post.get("like_count"),
                      len(post.get("comments") or []), len(kept), cfg.max_posts)
            await self._delay()
        return kept

    async def _load_post(self, page: Page, code: str) -> dict | None:
        await self._drain_responses()
        self._current = code
        if not await self._goto(page, f"{BASE}/p/{code}/"):
            return self.posts.get(code)
        await self._check_blocked(page, retry_url=f"{BASE}/p/{code}/")
        await page.wait_for_timeout(2500)
        post = self.posts.get(code)
        # Always read the post page's embedded JSON: grid/XHR sightings often lack
        # fields only the post page carries (reshare_count, media_repost_count...).
        # merge_post only fills gaps, so nothing already known is overwritten.
        for text in await self._eval(page, _JS_JSON_SCRIPTS, []) or []:
            try:
                self.ingest(json.loads(text))
            except ValueError:
                continue
        post = self.posts.get(code)
        if post is None or post.get("taken_at") is None:
            # Last resort: the web media-info endpoint the app itself calls.
            data = await self._fetch_json(
                page, f"{BASE}/api/v1/media/{post['post_id']}/info/" if post and post.get("post_id")
                else f"{BASE}/p/{code}/?__a=1&__d=dis")
            if data:
                self.ingest(data)
            post = self.posts.get(code)
        return post

    async def _load_comments(self, page: Page, post: dict) -> None:
        """All comments and their replies, paged through Instagram's comments
        API like the app does (scrolling only surfaces the first ~15). Falls
        back to scrolling the page when the API is unavailable."""
        limit = self.cfg.max_comments  # None = all
        budget = self.cfg.max_comment_fetch_seconds
        self._comment_deadline = (asyncio.get_running_loop().time() + budget) if budget else None
        self._comments_truncated = None
        if post.get("post_id") and (post.get("comment_count") or 0) > 0:
            self._comment_failures = 0
            fetched = await self._fetch_all_comments(page, post["post_id"], limit)
            if fetched is not None:
                post["comments"] = parsing.merge_comments(post.get("comments") or [], fetched)
                post["comments_source"] = "api"
                if limit is None and not self._comments_truncated \
                        and len(post["comments"]) < (post.get("comment_count") or 0):
                    await self._load_hidden_comments(page, post)
                post["comment_fetch_failures"] = self._comment_failures
                if self._comments_truncated:
                    post["comments_truncated"] = self._comments_truncated
                return
        # Fallback: keep pressing "load more" until 3 rounds bring nothing new
        # (500 rounds is only a runaway guard).
        stall = 0
        for _ in range(500):
            have = len(post.get("comments") or [])
            if limit is not None and have >= limit:
                return
            if self._out_of_comment_time():
                post["comments_truncated"] = "time_limit"
                break
            await self._eval(page, _JS_MORE_COMMENTS, 0)
            await page.wait_for_timeout(int(random.uniform(1200, 2200)))
            stall = stall + 1 if len(post.get("comments") or []) == have else 0
            if stall >= 3:
                break
        post["comments_source"] = "page_scroll"

    async def _load_hidden_comments(self, page: Page, post: dict) -> None:
        """Comments the API paging does not return: Instagram folds filtered
        comments behind "View hidden comments" at the end of the post's comment
        list and only sends them once that is pressed. Scroll the comment panel
        with the mouse wheel (what makes the page load more) to its end, press
        the button, and keep the comments that arrive (captured responses are
        filed under this post), then fetch their replies."""
        before = len(post.get("comments") or [])
        stall, rounds, clicks, hidden_clicks, last_items = 0, 0, 0, 0, -1
        self._watch_comment_urls = True
        try:
            while rounds < 600 and not self._out_of_comment_time():
                rounds += 1
                state = await self._eval(page, _JS_HIDDEN_COMMENTS, {}) or {}
                clicks += state.get("clicked") or 0
                hidden_clicks += state.get("hidden") or 0
                if state.get("found"):
                    try:
                        await page.mouse.move(state["x"], state["y"])
                        await page.mouse.wheel(0, 5000)
                    except Exception:
                        pass
                await page.wait_for_timeout(int(random.uniform(1200, 2000)))
                await self._drain_responses()
                items = state.get("items") or 0
                # Nothing pressed and the panel no longer grows: its end is reached.
                stall = stall + 1 if not state.get("clicked") and items == last_items else 0
                last_items = items
                if stall >= 5:
                    break
        finally:
            self._watch_comment_urls = False
        new = [c for c in (post.get("comments") or [])[before:] if not c.get("parent_comment_id")]
        _log.info("event=hidden_comments_done shortcode=%s rounds=%d clicks=%d hidden_clicks=%d "
                  "panel_items=%d new_top_level=%d",
                  post.get("shortcode"), rounds, clicks, hidden_clicks, last_items, len(new))
        if not hidden_clicks:
            await self._save_debug(page, f"hidden_comments_{post.get('shortcode')}")
        if not new:
            return
        post["comments_source"] = "api+page"
        have: dict[str, int] = {}
        for c in post.get("comments") or []:
            if c.get("parent_comment_id"):
                have[c["parent_comment_id"]] = have.get(c["parent_comment_id"], 0) + 1
        for c in new:
            pk = c.get("comment_id")
            if pk and (c.get("reply_count") or 0) > have.get(pk, 0) and not self._out_of_comment_time():
                replies = await self._fetch_replies(page, post["post_id"], pk, c["reply_count"])
                post["comments"] = parsing.merge_comments(post.get("comments") or [], replies)

    def _out_of_comment_time(self) -> bool:
        if self._comment_deadline is None:
            return False
        if asyncio.get_running_loop().time() < self._comment_deadline:
            return False
        if not self._comments_truncated:
            self._comments_truncated = "time_limit"
            _log.warning("event=comments_time_limit seconds=%s", self.cfg.max_comment_fetch_seconds)
        return True

    async def _comment_pause(self, factor: float) -> None:
        """Pause between comment requests, paced by the same min/max delay
        settings as everything else (H1)."""
        await self._delay(factor)

    async def _fetch_json_retry(self, page: Page, url: str, attempts: int | None = None):
        """``_fetch_json`` with backoff. Instagram throttles bursts of comment
        requests (429 / "please wait"); a failed page must be retried, not
        skipped, because its cursor is the only way to the pages after it.
        Gone/bad requests (404...) are not retried; 429 waits twice as long."""
        factors = _COMMENT_RETRY_FACTORS if attempts is None else _COMMENT_RETRY_FACTORS[: max(attempts - 1, 0)]
        data = await self._fetch_json(page, url)
        for factor in factors:
            if data is not None:
                return data
            status = self._last_fetch_status
            if status in _NO_RETRY_STATUSES or self._out_of_comment_time():
                break
            wait = factor * self.cfg.min_delay_seconds * (2 if status == 429 else 1)
            _log.warning("event=comments_fetch_retry url=%s status=%s wait=%.0fs", url[:110], status, wait)
            await asyncio.sleep(wait * random.uniform(1.0, 1.3))
            data = await self._fetch_json(page, url)
        if data is None:
            self._comment_failures += 1
            _log.warning("event=comments_fetch_gave_up url=%s status=%s", url[:110], self._last_fetch_status)
        return data

    async def _fetch_all_comments(self, page: Page, media_id: str, limit: int | None) -> list[dict] | None:
        """Top-level comments (both cursors), then every reply of each kept
        comment (child_comments, head and tail cursors). ``limit`` caps the
        top-level comments only: a kept comment always comes with all of its
        replies. None when the API is unavailable (first call fails)."""
        top: list[dict] = []
        seen_ids: set[str] = set()
        reply_counts: dict[str, int] = {}
        previews: dict[str, list[dict]] = {}
        base = f"{BASE}/api/v1/media/{media_id}/comments/?can_support_threading=true&permalink_enabled=false"
        # Instagram pages comments in both directions: next_min_id (with
        # has_more_headload_comments) and next_max_id (with has_more_comments);
        # which one it sends depends on the post. Follow every cursor until no
        # page is left. A cursor is only visited once, so this always ends.
        queue: list[str] = [""]
        tried: set[str] = set()
        empty_pages = 0
        page_no = 0
        expected_total = None
        while queue and page_no < self.cfg.max_comment_pages:
            if page_no and self._out_of_comment_time():
                break
            q = queue.pop(0)
            if q in tried:
                continue
            tried.add(q)
            # The first call only checks the API works: fail fast to the scroll fallback.
            data = await self._fetch_json_retry(page, base + q, attempts=2 if page_no == 0 else None)
            if data is None:
                if page_no == 0:
                    return None
                continue
            page_no += 1
            expected_total = data.get("comment_count") or expected_total
            new = 0
            for raw in data.get("comments") or []:
                c = parsing.parse_comment(raw)
                key = parsing.comment_key(c)
                if key in seen_ids:
                    continue
                seen_ids.add(key)
                top.append(c)
                new += 1
                pk = c.get("comment_id") or ""
                if raw.get("child_comment_count"):
                    reply_counts[pk] = int(raw["child_comment_count"])
                kids = [parsing.parse_comment(k) for k in raw.get("preview_child_comments") or []
                        if isinstance(k, dict)]
                for k in kids:
                    k["parent_comment_id"] = k.get("parent_comment_id") or pk
                if kids:
                    previews[pk] = kids
            if limit is not None and len(top) >= limit:
                top = top[:limit]
                break
            # Pages that bring nothing new while still handing out cursors:
            # only a runaway guard, real paging ends when the cursors stop.
            empty_pages = 0 if new else empty_pages + 1
            if empty_pages >= 10:
                _log.warning("event=comments_paging_stalled media_id=%s top_level=%d", media_id, len(top))
                break
            if data.get("next_max_id") and data.get("has_more_comments", True):
                queue.append(f"&max_id={quote(str(data['next_max_id']))}")
            if data.get("next_min_id") and data.get("has_more_headload_comments", True):
                queue.append(f"&min_id={quote(str(data['next_min_id']))}")
            await self._comment_pause(0.3)
        _log.info("event=comments_paged media_id=%s pages=%d top_level=%d expected_total=%s",
                  media_id, page_no, len(top), expected_total)
        out = list(top)
        requests = 0
        for c in top:
            pk = c.get("comment_id") or ""
            expected = reply_counts.get(pk) or 0
            got = list(previews.get(pk) or [])
            if expected > len(got) and pk and not self._out_of_comment_time():
                fetched = await self._fetch_replies(page, media_id, pk, expected)
                got = parsing.merge_comments(got, fetched)
                requests += 1
                if requests % 40 == 0:  # pace long reply runs to stay under the rate limit
                    await self._comment_pause(4.0)
            out.extend(got)
        return out

    async def _fetch_replies(self, page: Page, media_id: str, parent_id: str, expected: int) -> list[dict]:
        """Every reply of one comment, paged with both child cursors until
        Instagram has no more (``expected`` is only used in the log)."""
        replies: list[dict] = []
        reply_ids: set[str] = set()
        params, seen = [""], set()
        empty_pages = 0
        while params and len(seen) < self.cfg.max_comment_pages:
            if seen and self._out_of_comment_time():
                break
            q = params.pop(0)
            if q in seen:
                continue
            seen.add(q)
            url = f"{BASE}/api/v1/media/{media_id}/comments/{parent_id}/child_comments/{q}"
            data = await self._fetch_json_retry(page, url)
            if data is None:
                continue
            new = 0
            for raw in data.get("child_comments") or []:
                c = parsing.parse_comment(raw)
                key = parsing.comment_key(c)
                if key in reply_ids:
                    continue
                reply_ids.add(key)
                c["parent_comment_id"] = c.get("parent_comment_id") or parent_id
                replies.append(c)
                new += 1
            empty_pages = 0 if new else empty_pages + 1
            if empty_pages >= 10:
                break
            if data.get("has_more_tail_child_comments") and data.get("next_max_child_cursor"):
                params.append(f"?max_id={quote(str(data['next_max_child_cursor']))}")
            if data.get("has_more_head_child_comments") and data.get("next_min_child_cursor"):
                params.append(f"?min_id={quote(str(data['next_min_child_cursor']))}")
            await self._comment_pause(0.25)
        if len(replies) < expected:
            _log.info("event=replies_short parent=%s got=%d expected=%d", parent_id, len(replies), expected)
        return replies

    async def _author_profile(self, page: Page, post: dict) -> dict | None:
        username = (post.get("owner") or {}).get("username")
        if not username:
            return None
        key = username.lower()
        prof = self.profiles.get(key)
        if prof and prof.get("follower_count") is not None:
            return prof
        data = await self._fetch_json(
            page, f"{BASE}/api/v1/users/web_profile_info/?username={quote(username)}")
        if data:
            self.ingest(data)
        prof = self.profiles.get(key)
        if not prof or prof.get("follower_count") is None:
            prof = await self._profile_from_page(page, username) or prof
        await self._delay(0.5)
        return prof

    async def _profile_from_page(self, page: Page, username: str) -> dict | None:
        """Open the profile page: its own XHRs are captured by ``ingest``; the
        meta description ("12K Followers, 300 Following, 812 Posts") is the
        fallback when no profile JSON arrives."""
        key = username.lower()
        await self._drain_responses()
        self._current = None  # profile payloads must not be read as comments
        if not await self._goto(page, f"{BASE}/{quote(username)}/"):
            return self.profiles.get(key)
        await self._check_blocked(page, retry_url=f"{BASE}/{quote(username)}/")
        try:
            await page.wait_for_selector('header, meta[property="og:description"]', timeout=10_000)
        except Exception:
            pass
        await page.wait_for_timeout(2000)
        prof = self.profiles.get(key)
        if prof and prof.get("follower_count") is not None:
            return prof
        meta = await self._eval(page, _JS_PROFILE_META, None)
        parsed = parsing.profile_from_meta(meta or {}, username)
        if parsed:
            self.profiles[key] = {**(prof or {}), **{k: v for k, v in parsed.items() if v not in (None, [], "")}}
        return self.profiles.get(key)

    # ── helpers ─────────────────────────────────────────────────────────

    async def _goto(self, page: Page, url: str, attempts: int = 2) -> bool:
        for i in range(attempts):
            try:
                await page.goto(url, wait_until="domcontentloaded")
                return True
            except Exception as exc:
                _log.warning("event=nav_failed url=%s attempt=%d error=%s", url[:100], i + 1, exc)
                await page.wait_for_timeout(3000 * (i + 1))
        return False

    async def _check_blocked(self, page: Page, retry_url: str | None = None) -> None:
        """Raise / wait when Instagram shows an account checkpoint or a rate
        limit instead of the requested page. After a checkpoint is completed
        in the visible window Instagram lands on its home page, so
        ``retry_url`` (the page that was wanted) is opened again."""
        kind = checkpoint_kind(page.url)
        if kind is not None:
            await self._wait_out_checkpoint(page, *kind)
            if retry_url:
                await self._goto(page, retry_url)
                if checkpoint_kind(page.url) is not None:  # a second checkpoint in a row
                    await self._wait_out_checkpoint(page, *checkpoint_kind(page.url))
                    await self._goto(page, retry_url)
        try:
            text = await page.locator("body").inner_text(timeout=4000)
        except Exception:
            return
        if _RATE_LIMIT_RE.search(text[:3000]):
            await self._save_debug(page, "rate_limited")
            raise RateLimited("Instagram asked to wait before continuing")

    async def _wait_out_checkpoint(self, page: Page, severity: str, label: str) -> None:
        url = page.url
        await self._save_debug(page, "checkpoint")
        if severity == "fatal":
            raise LoginRequired(f"{CHECKPOINT_MARKER}: Instagram has {label} this account ({url}); "
                                "use a different scraping account")

        async def _clear_check() -> bool:
            return checkpoint_kind(page.url) is None

        try:
            await captcha_manager.handle_challenge(
                platform="instagram", job_id=self.cfg.job_id, checkpoint_kind=label,
                headless=self.cfg.headless, wait_for_clear=_clear_check,
                wait_seconds=self.cfg.captcha_wait_seconds,
            )
        except CaptchaUnresolvedError as exc:
            # CHECKPOINT_MARKER kept in the message: orchestrator.engine's
            # _NON_RETRYABLE_MARKERS matches on it so a retry doesn't just
            # land on the same checkpoint again.
            raise LoginRequired(f"{CHECKPOINT_MARKER}: Instagram {label}: {exc} ({page.url})") from exc
        await page.wait_for_timeout(2000)

    async def _fetch_json(self, page: Page, url: str):
        data = await self._eval(page, _JS_FETCH_JSON, None, [url, _IG_APP_ID])
        if not isinstance(data, dict) or "__status" in data or "__error" in data:
            self._last_fetch_status = ((data or {}).get("__status") or (data or {}).get("__error")
                                       if isinstance(data, dict) else data)
            _log.info("event=fetch_json_failed url=%s result=%s", url[:100],
                      (data or {}).get("__status") or (data or {}).get("__error") if isinstance(data, dict) else data)
            return None
        return data

    async def _dismiss(self, page: Page) -> None:
        await self._eval(page, _JS_DISMISS, None)

    async def _delay(self, factor: float = 1.0) -> None:
        await asyncio.sleep(random.uniform(self.cfg.min_delay_seconds, self.cfg.max_delay_seconds) * factor)

    async def _eval(self, page: Page, script: str, default=None, arg=None):
        try:
            return await (page.evaluate(script, arg) if arg is not None else page.evaluate(script))
        except Exception:
            return default

    async def _save_debug(self, page: Page, tag: str) -> None:
        if not self.cfg.debug_dir:
            return
        try:
            d = Path(self.cfg.debug_dir) / "instagram"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{tag}.html").write_text(await page.content(), encoding="utf-8")
            await page.screenshot(path=str(d / f"{tag}.png"))
        except Exception:
            pass
