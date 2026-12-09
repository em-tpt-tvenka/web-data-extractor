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
from urllib.parse import quote

from playwright.async_api import Page, async_playwright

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
# Scroll every scrollable panel (the comment list sits in its own scroller) and
# press "load more comments" style buttons.
_JS_MORE_COMMENTS = r"""
() => {
  let clicked = 0;
  for (const el of document.querySelectorAll('button, div[role="button"], span[role="button"]')) {
    const label = ((el.getAttribute('aria-label') || '') + ' ' + (el.innerText || '')).toLowerCase();
    if (/load more comments|view all \d* ?comments|view more comments|more comments/.test(label)) {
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


class LoginRequired(RuntimeError):
    pass


class RateLimited(RuntimeError):
    pass


@dataclass
class EngineConfig:
    hashtags: list[str] = field(default_factory=list)
    profiles: list[str] = field(default_factory=list)
    max_posts: int = 20
    max_pages: int = 1
    sort_by: str = "relevance"
    include_comments: bool = True
    max_comments: int | None = None  # None = all comments
    max_comment_pages: int = 200       # safety bound per post (~15 comments per page)
    fetch_profiles: bool = True
    # Adapter filter: returns None to keep a post, or a short rejection reason.
    keep: Callable[[dict], str | None] | None = None
    # Second filter, after comments/profile are loaded (content type needs the
    # author's followers, sentiment needs the text): None keeps the post.
    keep_final: Callable[[dict], str | None] | None = None
    # Candidates visited at most = max_posts * this (bounds runtime on strict filters).
    candidate_factor: int = 4
    headless: bool = False
    browser_channel: str = "chrome"
    chrome_profile_dir: str | None = None
    nav_timeout_ms: int = 90_000
    captcha_wait_seconds: int = 300
    min_delay_seconds: float = 3.0
    max_delay_seconds: float = 7.0
    username: str | None = None
    password: str | None = None
    session_id: str | None = None
    debug_dir: str | None = None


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
        self.sources_scanned: dict[str, int] = {}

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

            ctx, browser, route = await net_routing.open_routed_context(
                pw, "instagram", headless=cfg.headless, channel=cfg.browser_channel,
                profile_dir=cfg.chrome_profile_dir, user_agent=random_user_agent(UA),
                launch_args=launch_args, on_context=_on_context)
            _log.info("event=browser_launched route=%s", route.value)
            ctx.on("response", lambda resp: asyncio.ensure_future(self._on_response(resp)))
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            page.set_default_navigation_timeout(cfg.nav_timeout_ms)
            try:
                page = await self._ensure_logged_in(page, ctx)
                await self._discover(page)
                _log.info("event=discovery_done candidates=%d", len(self.candidates))
                kept = await self._visit_posts(page)
            except LoginRequired as exc:
                self.aborted = f"login_required: {exc}"
                _log.error("event=login_required error=%s", exc)
            except RateLimited as exc:
                self.aborted = f"rate_limited: {exc}"
                _log.error("event=rate_limited error=%s", exc)
            except Exception as exc:  # keep whatever was collected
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

    async def _on_response(self, resp) -> None:
        url = resp.url
        if "instagram.com" not in url or not ("/api/v1/" in url or "/graphql" in url):
            return
        try:
            if "json" not in (resp.headers.get("content-type") or "") and "/graphql" not in url:
                return
            payload = await resp.json()
        except Exception:
            return
        m = _MEDIA_COMMENTS_RE.search(url)
        target = self._post_id_to_code.get(m.group(1)) if m else None
        self.ingest(payload, comment_target=target)

    def ingest(self, payload, comment_target: str | None = None) -> int:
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
            target = comment_target or self._current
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
        if await self._logged_in(ctx):
            _log.info("event=session_ok")
            return page
        if cfg.session_id and await self._login_with_session_cookie(page, ctx):
            return page
        if cfg.username and cfg.password:
            _log.info("event=login_attempt user=%s", cfg.username)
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
        if "/accounts/login" not in page.url and "/challenge" not in page.url:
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
                "expires": int(datetime.now(timezone.utc).timestamp()) + 180 * 86400,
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

    def _add_candidate(self, code: str, source: str) -> None:
        if code and code not in self._seen_candidates:
            self._seen_candidates.add(code)
            self.candidates.append((code, source))

    async def _discover(self, page: Page) -> None:
        cfg = self.cfg
        limit = max(cfg.max_posts * cfg.candidate_factor, cfg.max_posts)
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
        await self._check_blocked(page)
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
        for code, source in self.candidates:
            if len(kept) >= cfg.max_posts:
                break
            self.posts_visited += 1
            try:
                post = await self._load_post(page, code)
            except (LoginRequired, RateLimited):
                raise
            except Exception as exc:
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
                    post["comments"] = (post.get("comments") or [])[: cfg.max_comments]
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
        self._current = code
        if not await self._goto(page, f"{BASE}/p/{code}/"):
            return self.posts.get(code)
        await self._check_blocked(page)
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
        if post.get("post_id") and (post.get("comment_count") or 0) > 0:
            fetched = await self._fetch_all_comments(page, post["post_id"], limit)
            if fetched is not None:
                post["comments"] = parsing.merge_comments(post.get("comments") or [], fetched)
                post["comments_source"] = "api"
                return
        stall = 0
        for _ in range(12):
            have = len(post.get("comments") or [])
            if limit is not None and have >= limit:
                return
            await self._eval(page, _JS_MORE_COMMENTS, 0)
            await page.wait_for_timeout(int(random.uniform(1200, 2200)))
            stall = stall + 1 if len(post.get("comments") or []) == have else 0
            if stall >= 3:
                break
        post["comments_source"] = "page_scroll"

    async def _fetch_all_comments(self, page: Page, media_id: str, limit: int | None) -> list[dict] | None:
        """Top-level comments (min_id paging) then replies (child_comments,
        head and tail cursors). None when the first API call fails."""
        out: list[dict] = []
        parents: list[tuple[str, int]] = []
        cursor = None
        for page_no in range(self.cfg.max_comment_pages):
            url = f"{BASE}/api/v1/media/{media_id}/comments/?can_support_threading=true&permalink_enabled=false"
            if cursor:
                url += f"&min_id={quote(cursor)}"
            data = await self._fetch_json(page, url)
            if data is None:
                return None if page_no == 0 else out
            for raw in data.get("comments") or []:
                out.append(parsing.parse_comment(raw))
                if raw.get("child_comment_count"):
                    parents.append((str(raw.get("pk")), int(raw["child_comment_count"])))
            if limit is not None and len(out) >= limit:
                return out[:limit]
            cursor = data.get("next_min_id")
            if not cursor:
                break
            await asyncio.sleep(random.uniform(0.8, 1.6))
        for parent_id, expected in parents:
            if limit is not None and len(out) >= limit:
                break
            out.extend(await self._fetch_replies(page, media_id, parent_id, expected))
        return out[:limit] if limit is not None else out

    async def _fetch_replies(self, page: Page, media_id: str, parent_id: str, expected: int) -> list[dict]:
        replies: list[dict] = []
        params, seen = [""], set()
        for _ in range(max(1, min(50, expected // 3 + 2))):
            if not params:
                break
            q = params.pop(0)
            if q in seen:
                continue
            seen.add(q)
            data = await self._fetch_json(
                page, f"{BASE}/api/v1/media/{media_id}/comments/{parent_id}/child_comments/{q}")
            if data is None:
                break
            for raw in data.get("child_comments") or []:
                c = parsing.parse_comment(raw)
                c["parent_comment_id"] = c.get("parent_comment_id") or parent_id
                replies.append(c)
            if data.get("has_more_tail_child_comments") and data.get("next_max_child_cursor"):
                params.append(f"?max_id={quote(str(data['next_max_child_cursor']))}")
            if data.get("has_more_head_child_comments") and data.get("next_min_child_cursor"):
                params.append(f"?min_id={quote(str(data['next_min_child_cursor']))}")
            await asyncio.sleep(random.uniform(0.5, 1.0))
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
        self._current = None  # profile payloads must not be read as comments
        if not await self._goto(page, f"{BASE}/{quote(username)}/"):
            return self.profiles.get(key)
        await self._check_blocked(page)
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

    async def _check_blocked(self, page: Page) -> None:
        url = page.url
        if "/accounts/login" in url or "/challenge" in url:
            if self.cfg.headless:
                raise LoginRequired(f"redirected to {url}")
            _log.warning("event=checkpoint_wait url=%s seconds=%d msg=complete the check in the browser",
                         url, self.cfg.captcha_wait_seconds)
            waited = 0
            while waited < self.cfg.captcha_wait_seconds:
                await page.wait_for_timeout(5000)
                waited += 5
                if "/accounts/login" not in page.url and "/challenge" not in page.url:
                    return
            raise LoginRequired(f"stuck on {page.url}")
        try:
            text = await page.locator("body").inner_text(timeout=4000)
        except Exception:
            return
        if _RATE_LIMIT_RE.search(text[:3000]):
            await self._save_debug(page, "rate_limited")
            raise RateLimited("Instagram asked to wait before continuing")

    async def _fetch_json(self, page: Page, url: str):
        data = await self._eval(page, _JS_FETCH_JSON, None, [url, _IG_APP_ID])
        if not isinstance(data, dict) or "__status" in data or "__error" in data:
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
