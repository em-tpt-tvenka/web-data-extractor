from __future__ import annotations

import asyncio
import json
import random
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

from playwright.async_api import Page, async_playwright

from app.core.exceptions import ScrapingError
from app.core.logging import get_logger
from app.platforms.browser import proxy_settings, random_user_agent
from app.platforms.browser_launch import with_chrome_fallback
from app.platforms.common import now_iso
from app.platforms.youtube import parsing

_log = get_logger("youtube.engine")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_STEALTH = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
window.chrome = { runtime: {} };
"""

_JS_SEARCH_RESULTS = r"""
() => {
  const out = [];
  const seen = new Set();
  for (const card of document.querySelectorAll('ytd-video-renderer')) {
    const a = card.querySelector('a#video-title');
    if (!a) continue;
    const href = a.getAttribute('href') || '';
    if (!href.includes('/watch?v=')) continue;
    const title = (a.getAttribute('title') || a.innerText || '').trim();
    const ch = card.querySelector('#channel-name a, ytd-channel-name a');
    const channelTitle = ch ? (ch.innerText || '').trim() : null;
    const meta = [...card.querySelectorAll('#metadata-line span')].map(s => (s.innerText || '').trim());
    const url = href.startsWith('http') ? href : ('https://www.youtube.com' + href);
    const key = url.split('&')[0];
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ url: key, title, channel_title: channelTitle, meta });
  }
  return out;
}
"""

_JS_WATCH_META = r"""
() => {
  const txt = (sel) => {
    const el = document.querySelector(sel);
    return el ? (el.innerText || el.textContent || '').trim() : null;
  };
  const pr = window.ytInitialPlayerResponse || {};
  const vd = pr.videoDetails || {};
  const mf = (pr.microformat && pr.microformat.playerMicroformatRenderer) || {};

  // Title
  const title = txt('h1.ytd-watch-metadata yt-formatted-string')
    || txt('h1.ytd-watch-metadata')
    || txt('#title h1')
    || vd.title
    || null;

  // Channel
  const chEl = document.querySelector('#owner #channel-name a, ytd-video-owner-renderer #channel-name a');
  const channel_title = (chEl && (chEl.innerText || '').trim()) || vd.author || null;
  const channel_url = chEl ? chEl.getAttribute('href') : null;
  const chAvatarEl = document.querySelector('#owner #avatar img, ytd-video-owner-renderer #avatar img');
  const channel_avatar = chAvatarEl ? (chAvatarEl.getAttribute('src') || null) : null;
  const subEl = document.querySelector('#owner-sub-count, ytd-video-owner-renderer #owner-sub-count');
  const channel_subscribers = subEl ? (subEl.innerText || '').trim() : null;
  const channel_verified = !!document.querySelector(
    '#owner ytd-badge-supported-renderer .badge-style-type-verified, ytd-video-owner-renderer ytd-badge-supported-renderer'
  );

  // Description (prefer expanded DOM, fall back to playerResponse)
  const descEl = document.querySelector('#description-inline-expander yt-attributed-string, #description-inner #description, ytd-text-inline-expander #expanded');
  const description = (descEl && (descEl.innerText || '').trim()) || vd.shortDescription || null;

  // View count
  let view_count = vd.viewCount || null;
  if (!view_count) {
    const infoEl = document.querySelector('#info-container #info, ytd-watch-info-text #info');
    if (infoEl) {
      const m = (infoEl.innerText || '').match(/([\d,.]+\s*[KMB]?)\s+views?/i);
      if (m) view_count = m[1];
    }
  }

  // Like count (try button text, aria-label, and ytInitialData)
  let like_count = null;
  const likeBtn = document.querySelector(
    'like-button-view-model button, segmented-like-dislike-button-view-model button[aria-label*="like" i], #top-level-buttons-computed ytd-toggle-button-renderer button'
  );
  if (likeBtn) {
    const btnTxt = (likeBtn.innerText || '').trim();
    if (btnTxt && /^[\d,.]+\s*[KMB]?$/i.test(btnTxt)) {
      like_count = btnTxt;
    } else {
      const aria = likeBtn.getAttribute('aria-label') || '';
      const m = aria.match(/([\d,.]+\s*[KMB]?)\s+other\s+people|([\d,.]+\s*[KMB]?)\s+likes?/i);
      if (m) like_count = m[1] || m[2];
    }
  }

  // Comment count from comments header
  let comment_count = null;
  const cmtHdr = txt('ytd-comments-header-renderer #count .count-text, ytd-comments-header-renderer #count');
  if (cmtHdr) {
    const m = cmtHdr.match(/([\d,.]+\s*[KMB]?)/);
    if (m) comment_count = m[1];
  }

  // Publish date
  let published_at = mf.publishDate || mf.uploadDate || null;
  if (!published_at) {
    const infoTxt = txt('#info-container #info, #info-strings yt-formatted-string');
    if (infoTxt) {
      const m = infoTxt.match(/([A-Z][a-z]{2,8}\s+\d{1,2},\s+\d{4}|\d+\s+(?:second|minute|hour|day|week|month|year)s?\s+ago)/i);
      if (m) published_at = m[1];
    }
  }

  const thumbs = (vd.thumbnail && vd.thumbnail.thumbnails) || [];
  const thumbnail_url = thumbs.length ? thumbs[thumbs.length - 1].url : null;

  let duration = null;
  if (vd.lengthSeconds) {
    const sec = parseInt(vd.lengthSeconds, 10);
    if (!isNaN(sec) && sec > 0) duration = `PT${sec}S`;
  }

  return {
    title,
    description,
    channel_id: vd.channelId || null,
    channel_title,
    channel_url,
    channel_avatar,
    channel_subscribers,
    channel_verified,
    published_at,
    duration,
    tags: Array.isArray(vd.keywords) ? vd.keywords : [],
    category_id: mf.category || null,
    thumbnail_url,
    view_count,
    like_count,
    comment_count,
  };
}
"""

_JS_COMMENTS = r"""
() => {
  const readComment = (node) => {
    if (!node) return null;
    const authorEl = node.querySelector('#author-text, #header-author a');
    const textEl = node.querySelector('#content-text, yt-attributed-string#content-text');
    const likeEl = node.querySelector('#vote-count-middle, #like-button span[role="text"]');
    const timeEl = node.querySelector('#published-time-text a, .published-time-text a, #published-time-text');
    const avatarEl = node.querySelector('#author-thumbnail img');
    const text = textEl ? (textEl.innerText || '').trim() : '';
    if (!text) return null;
    return {
      author_name: authorEl ? (authorEl.innerText || '').trim() : null,
      author_channel_url: authorEl ? authorEl.getAttribute('href') : null,
      author_avatar: avatarEl ? avatarEl.getAttribute('src') : null,
      text,
      like_count: likeEl ? (likeEl.innerText || likeEl.getAttribute('aria-label') || '').trim() : '0',
      published_text: timeEl ? (timeEl.innerText || '').trim() : null,
      permalink: (timeEl && timeEl.tagName === 'A') ? timeEl.getAttribute('href') : null,
    };
  };

  const out = [];
  for (const thread of document.querySelectorAll('ytd-comment-thread-renderer')) {
    const topNode = thread.querySelector('#comment, ytd-comment-view-model#comment, ytd-comment-renderer#comment');
    const top = readComment(topNode);
    if (!top) continue;
    const replyNodes = [...thread.querySelectorAll('ytd-comment-replies-renderer ytd-comment-view-model, ytd-comment-replies-renderer ytd-comment-renderer')];
    const replies = replyNodes.map(readComment).filter(Boolean);
    const replyBtn = thread.querySelector('#more-replies, ytd-comment-replies-renderer button');
    let replyCountText = replyBtn ? (replyBtn.innerText || replyBtn.getAttribute('aria-label') || '') : '';
    out.push({ top, replies, reply_count_text: replyCountText });
  }
  return out;
}
"""


class YouTubeAPIError(ScrapingError):
    """Raised when the YouTube Data API v3 rejects a request or cannot be reached."""

    def __init__(self, message: str, *, status_code: int | None = None, reason: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.reason = reason


@dataclass
class YouTubeEngineConfig:
    search_text: str
    api_key: str | None = None
    base_url: str = "https://www.googleapis.com/youtube/v3"
    timeout_seconds: int = 30
    max_videos: int = 10
    max_comments_per_video: int = 100
    order: str = "relevance"
    comment_order: str = "relevance"
    region_code: str | None = None
    relevance_language: str | None = None
    published_after: date | None = None
    published_before: date | None = None
    exclude_keywords: list[str] = field(default_factory=list)
    fetch_comments: bool = True
    include_replies: bool = True
    headless: bool = False
    browser_channel: str = "chrome"
    chrome_profile_dir: str | None = None
    nav_timeout_ms: int = 90_000


def _default_http_get(url: str, timeout: int) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        reason = None
        msg = f"YouTube API HTTP {exc.code}"
        try:
            payload = json.loads(raw) if raw else {}
            err = payload.get("error") or {}
            msg = err.get("message") or msg
            errs = err.get("errors") or []
            if errs and isinstance(errs[0], dict):
                reason = errs[0].get("reason")
        except Exception:
            if raw:
                msg = f"{msg}: {raw[:200]}"
        raise YouTubeAPIError(msg, status_code=exc.code, reason=reason) from exc
    except urllib.error.URLError as exc:
        raise YouTubeAPIError(f"YouTube API request failed: {exc.reason}") from exc


class YouTubeEngine:
    def __init__(
        self,
        cfg: YouTubeEngineConfig,
        *,
        http_get: Callable[[str, int], dict[str, Any]] | None = None,
    ) -> None:
        self.cfg = cfg
        self._http_get = http_get or _default_http_get
        self.warnings: list[str] = []
        self.api_calls: int = 0
        self.total_comments_fetched: int = 0
        self.pages_processed: int = 0
        self.mode: str = "api" if cfg.api_key else "playwright"

    async def _get_json(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self.cfg.api_key:
            raise YouTubeAPIError("youtube_api_key is not configured")
        clean = {k: v for k, v in params.items() if v is not None and v != ""}
        clean["key"] = self.cfg.api_key
        base = self.cfg.base_url.rstrip("/")
        url = f"{base}/{endpoint.lstrip('/')}?{urllib.parse.urlencode(clean)}"
        self.api_calls += 1
        return await asyncio.to_thread(self._http_get, url, self.cfg.timeout_seconds)

    # ── YouTube Data API v3 mode ─────────────────────────────────────────

    async def search_video_ids(self) -> list[str]:
        cfg = self.cfg
        excludes = [k.lower() for k in cfg.exclude_keywords if k]
        video_ids: list[str] = []
        seen: set[str] = set()
        page_token: str | None = None

        while len(video_ids) < cfg.max_videos:
            batch_size = min(50, max(1, cfg.max_videos - len(video_ids)))
            params: dict[str, Any] = {
                "part": "snippet",
                "type": "video",
                "q": cfg.search_text,
                "maxResults": batch_size,
                "order": cfg.order,
                "regionCode": cfg.region_code,
                "relevanceLanguage": cfg.relevance_language,
                "pageToken": page_token,
            }
            if cfg.published_after is not None:
                params["publishedAfter"] = f"{cfg.published_after.isoformat()}T00:00:00Z"
            if cfg.published_before is not None:
                params["publishedBefore"] = f"{cfg.published_before.isoformat()}T23:59:59Z"

            payload = await self._get_json("search", params)
            self.pages_processed += 1
            items = payload.get("items") or []
            if not items:
                break

            for item in items:
                vid = ((item.get("id") or {}).get("videoId")) or ""
                if not vid or vid in seen:
                    continue
                title = ((item.get("snippet") or {}).get("title") or "").lower()
                if excludes and any(k in title for k in excludes):
                    continue
                seen.add(vid)
                video_ids.append(vid)
                if len(video_ids) >= cfg.max_videos:
                    break

            page_token = payload.get("nextPageToken")
            if not page_token:
                break

        return video_ids

    async def fetch_video_details(self, video_ids: list[str]) -> list[dict[str, Any]]:
        by_id: dict[str, dict[str, Any]] = {}
        for i in range(0, len(video_ids), 50):
            chunk = video_ids[i : i + 50]
            payload = await self._get_json(
                "videos",
                {
                    "part": "snippet,statistics,contentDetails",
                    "id": ",".join(chunk),
                },
            )
            for item in payload.get("items") or []:
                parsed = parsing.parse_video_item(item)
                if parsed["video_id"]:
                    by_id[parsed["video_id"]] = parsed
        return [by_id[vid] for vid in video_ids if vid in by_id]

    async def fetch_comments(self, video_id: str) -> tuple[list[dict[str, Any]], bool]:
        cfg = self.cfg
        if not cfg.fetch_comments or cfg.max_comments_per_video <= 0:
            return [], False

        comments: list[dict[str, Any]] = []
        seen: set[str] = set()
        page_token: str | None = None
        part = "snippet,replies" if cfg.include_replies else "snippet"

        while len(comments) < cfg.max_comments_per_video:
            page_size = min(100, max(1, cfg.max_comments_per_video - len(comments)))
            try:
                payload = await self._get_json(
                    "commentThreads",
                    {
                        "part": part,
                        "videoId": video_id,
                        "maxResults": page_size,
                        "order": cfg.comment_order,
                        "textFormat": "plainText",
                        "pageToken": page_token,
                    },
                )
            except YouTubeAPIError as exc:
                if exc.status_code == 403 and exc.reason == "commentsDisabled":
                    _log.info("event=youtube_comments_disabled video_id=%s", video_id)
                    self.warnings.append(f"youtube:{video_id}: comments disabled by uploader")
                    return comments, True
                raise

            items = payload.get("items") or []
            if not items:
                break

            for thread in items:
                for parsed in parsing.parse_comment_thread(
                    thread, video_id, include_replies=cfg.include_replies
                ):
                    cid = parsed["comment_id"]
                    if not cid or cid in seen:
                        continue
                    seen.add(cid)
                    comments.append(parsed)
                    if len(comments) >= cfg.max_comments_per_video:
                        break
                if len(comments) >= cfg.max_comments_per_video:
                    break

            page_token = payload.get("nextPageToken")
            if not page_token:
                break

        return comments, False

    async def fetch_channel_details(self, channel_ids: list[str]) -> dict[str, dict[str, Any]]:
        unique = [c for c in dict.fromkeys(channel_ids) if c]
        out: dict[str, dict[str, Any]] = {}
        for i in range(0, len(unique), 50):
            chunk = unique[i : i + 50]
            try:
                payload = await self._get_json(
                    "channels",
                    {"part": "snippet,statistics", "id": ",".join(chunk)},
                )
            except YouTubeAPIError as exc:
                _log.warning("event=youtube_channels_failed error=%s", exc)
                break
            for item in payload.get("items") or []:
                cid = str(item.get("id") or "")
                if not cid:
                    continue
                sn = item.get("snippet") or {}
                st = item.get("statistics") or {}
                custom = sn.get("customUrl")
                out[cid] = {
                    "channel_username": custom if custom and custom.startswith("@") else (f"@{custom}" if custom else None),
                    "channel_avatar": parsing.best_thumbnail(sn.get("thumbnails")),
                    "channel_subscribers": parsing.to_int(st.get("subscriberCount")),
                    "channel_country": sn.get("country"),
                }
        return out

    async def _run_api(self) -> list[dict[str, Any]]:
        cfg = self.cfg
        video_ids = await self.search_video_ids()
        if not video_ids:
            return []

        videos = await self.fetch_video_details(video_ids)
        channels = await self.fetch_channel_details([v.get("channel_id") for v in videos if v.get("channel_id")])
        scraped_at = now_iso()
        for video in videos:
            ch = channels.get(video.get("channel_id") or "")
            if ch:
                video.update({k: v for k, v in ch.items() if v is not None})
                if ch.get("channel_username"):
                    video["channel_url"] = f"https://www.youtube.com/{ch['channel_username']}"
            video["scraped_at"] = scraped_at
            video["search_query"] = cfg.search_text
            if cfg.fetch_comments and cfg.max_comments_per_video > 0 and video.get("comment_count") != 0:
                try:
                    comments, disabled = await self.fetch_comments(video["video_id"])
                except YouTubeAPIError as exc:
                    _log.warning(
                        "event=youtube_comments_failed video_id=%s error=%s",
                        video["video_id"],
                        exc,
                    )
                    self.warnings.append(f"youtube:{video['video_id']}: {exc}")
                    comments, disabled = [], False
            else:
                comments, disabled = [], False
            video["comments"] = comments
            video["comments_disabled"] = disabled
            self.total_comments_fetched += len(comments)
        return videos

    # ── Playwright navigation + scraping mode (no API key required) ──────

    @staticmethod
    def _search_url(query: str, order: str) -> str:
        params: dict[str, str] = {"search_query": query}
        sp = parsing.search_sort_param(order)
        if sp:
            params["sp"] = sp
        return "https://www.youtube.com/results?" + urllib.parse.urlencode(params)

    async def _dismiss_consent(self, page: Page) -> None:
        for sel in (
            "button:has-text('Accept all')",
            "button:has-text('Reject all')",
            "form[action*='consent'] button[type='submit']",
            "[aria-label*='Accept all' i]",
        ):
            try:
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible(timeout=1_000):
                    await loc.click(timeout=2_000)
                    await page.wait_for_timeout(1200)
                    return
            except Exception:
                continue

    async def _pw_search_videos(self, page: Page) -> list[dict[str, Any]]:
        cfg = self.cfg
        url = self._search_url(cfg.search_text, cfg.order)
        _log.info("event=youtube_pw_search url=%s", url[:120])
        await page.goto(url, wait_until="domcontentloaded", timeout=cfg.nav_timeout_ms)
        await page.wait_for_timeout(2000)
        await self._dismiss_consent(page)

        try:
            await page.wait_for_selector("ytd-video-renderer", timeout=12_000)
        except Exception:
            # Fallback: navigate via YouTube home search input if results didn't render.
            try:
                await page.goto("https://www.youtube.com", wait_until="domcontentloaded", timeout=cfg.nav_timeout_ms)
                await self._dismiss_consent(page)
                box = page.locator("input[name='search_query'], input#search").first
                if await box.count() > 0:
                    await box.click(timeout=3_000)
                    await box.fill(cfg.search_text)
                    await box.press("Enter")
                    await page.wait_for_selector("ytd-video-renderer", timeout=12_000)
            except Exception as exc:
                _log.warning("event=youtube_pw_search_fallback_failed error=%s", exc)

        self.pages_processed += 1
        excludes = [k.lower() for k in cfg.exclude_keywords if k]
        collected: list[dict[str, Any]] = []
        seen: set[str] = set()
        stagnant = 0

        for _ in range(6):
            cards = await page.evaluate(_JS_SEARCH_RESULTS) or []
            added = 0
            for card in cards:
                vid = parsing.extract_video_id_from_url(card.get("url"))
                if not vid or vid in seen:
                    continue
                title = (card.get("title") or "").lower()
                if excludes and any(k in title for k in excludes):
                    continue
                seen.add(vid)
                collected.append({**card, "video_id": vid})
                added += 1
                if len(collected) >= cfg.max_videos:
                    break
            if len(collected) >= cfg.max_videos:
                break
            stagnant = stagnant + 1 if added == 0 else 0
            if stagnant >= 2:
                break
            await page.evaluate("window.scrollBy(0, 1400)")
            await page.wait_for_timeout(1200)

        _log.info("event=youtube_pw_search_done query=%r videos=%d", cfg.search_text, len(collected))
        return collected

    async def _pw_expand_description(self, page: Page) -> None:
        for sel in (
            "#description-inner tp-yt-paper-button#expand",
            "ytd-text-inline-expander tp-yt-paper-button#expand",
            "#expand",
        ):
            try:
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible(timeout=1_000):
                    await loc.click(timeout=2_000)
                    await page.wait_for_timeout(400)
                    return
            except Exception:
                continue

    async def _pw_sort_comments(self, page: Page) -> None:
        if self.cfg.comment_order != "time":
            return
        try:
            menu = page.locator("ytd-comments-header-renderer #sort-menu tp-yt-paper-button#label").first
            if await menu.count() > 0 and await menu.is_visible(timeout=1_500):
                await menu.click(timeout=2_000)
                await page.wait_for_timeout(500)
                newest = page.locator("tp-yt-paper-listbox a:has-text('Newest first'), tp-yt-paper-item:has-text('Newest first')").first
                if await newest.count() > 0:
                    await newest.click(timeout=2_000)
                    await page.wait_for_timeout(1200)
        except Exception:
            pass

    async def _pw_scrape_comments(self, page: Page, video_id: str) -> tuple[list[dict[str, Any]], bool]:
        cfg = self.cfg
        if not cfg.fetch_comments or cfg.max_comments_per_video <= 0:
            return [], False

        # Scroll down so YouTube lazy-loads the #comments section.
        for _ in range(5):
            await page.evaluate("window.scrollBy(0, 750)")
            await page.wait_for_timeout(800)
            if await page.locator("ytd-comments #sections, ytd-comment-thread-renderer").count() > 0:
                break

        try:
            msg_el = page.locator("ytd-comments #message").first
            if await msg_el.count() > 0 and "turned off" in (await msg_el.inner_text(timeout=1_000)).lower():
                self.warnings.append(f"youtube:{video_id}: comments disabled by uploader")
                return [], True
        except Exception:
            pass

        await self._pw_sort_comments(page)

        try:
            await page.wait_for_selector("ytd-comment-thread-renderer", timeout=8_000)
        except Exception:
            return [], False

        last_count = 0
        stagnant = 0
        for _ in range(25):
            count = await page.locator("ytd-comment-thread-renderer").count()
            if count >= cfg.max_comments_per_video:
                break
            stagnant = stagnant + 1 if count <= last_count else 0
            if stagnant >= 2:
                break
            last_count = count
            await page.evaluate("window.scrollBy(0, 1400)")
            await page.wait_for_timeout(1100)

        if cfg.include_replies:
            try:
                reply_btns = page.locator("ytd-comment-thread-renderer #more-replies button, ytd-comment-thread-renderer #more-replies")
                total_btns = min(await reply_btns.count(), 15)
                for idx in range(total_btns):
                    btn = reply_btns.nth(idx)
                    try:
                        if await btn.is_visible(timeout=500):
                            await btn.scroll_into_view_if_needed(timeout=1_000)
                            await btn.click(timeout=1_500)
                            await page.wait_for_timeout(350)
                    except Exception:
                        continue
            except Exception:
                pass

        raw_threads = await page.evaluate(_JS_COMMENTS) or []
        comments: list[dict[str, Any]] = []
        seen: set[str] = set()
        for entry in raw_threads:
            top_raw = entry.get("top") or {}
            replies_raw = entry.get("replies") or []
            hint = parsing.parse_compact_count(entry.get("reply_count_text")) or len(replies_raw)
            top = parsing.normalize_pw_comment(
                video_id,
                top_raw,
                parent_comment_id=None,
                reply_count=hint,
            )
            if top["comment_id"] not in seen:
                seen.add(top["comment_id"])
                comments.append(top)
                if len(comments) >= cfg.max_comments_per_video:
                    break

            if cfg.include_replies:
                for rep_raw in replies_raw:
                    rep = parsing.normalize_pw_comment(
                        video_id,
                        rep_raw,
                        parent_comment_id=top["comment_id"],
                        reply_count=0,
                    )
                    if rep["comment_id"] not in seen:
                        seen.add(rep["comment_id"])
                        comments.append(rep)
                        if len(comments) >= cfg.max_comments_per_video:
                            break
            if len(comments) >= cfg.max_comments_per_video:
                break

        return comments, False

    async def _pw_scrape_video(self, page: Page, card: dict[str, Any]) -> dict[str, Any] | None:
        cfg = self.cfg
        vid = card["video_id"]
        url = card["url"]
        _log.info("event=youtube_pw_video_nav video_id=%s url=%s", vid, url)
        await page.goto(url, wait_until="domcontentloaded", timeout=cfg.nav_timeout_ms)
        await page.wait_for_timeout(1800)
        try:
            await page.wait_for_selector("h1.ytd-watch-metadata, #title h1", timeout=10_000)
        except Exception:
            pass
        await self._pw_expand_description(page)

        raw = await page.evaluate(_JS_WATCH_META) or {}
        if not raw.get("channel_title") and card.get("channel_title"):
            raw["channel_title"] = card["channel_title"]
        video = parsing.normalize_pw_video(vid, raw, fallback_title=card.get("title"))
        video["scraped_at"] = now_iso()
        video["search_query"] = cfg.search_text

        comments, disabled = await self._pw_scrape_comments(page, vid)
        video["comments"] = comments
        video["comments_disabled"] = disabled
        self.total_comments_fetched += len(comments)
        _log.info(
            "event=youtube_pw_video_done video_id=%s views=%s likes=%s comments=%d",
            vid,
            video.get("view_count"),
            video.get("like_count"),
            len(comments),
        )
        return video

    async def _run_playwright(self) -> list[dict[str, Any]]:
        cfg = self.cfg
        launch_args = ["--disable-blink-features=AutomationControlled", "--start-maximized"]
        viewport = {"width": 1440, "height": 900}
        videos: list[dict[str, Any]] = []

        async with async_playwright() as pw:
            async def _do_launch():
                if cfg.chrome_profile_dir:
                    return await pw.chromium.launch_persistent_context(
                        cfg.chrome_profile_dir,
                        channel=cfg.browser_channel,
                        headless=cfg.headless,
                        args=launch_args,
                        user_agent=random_user_agent(UA),
                        locale="en-IN",
                        viewport=viewport,
                        proxy=proxy_settings(),
                    )
                browser = await pw.chromium.launch(
                    headless=cfg.headless,
                    channel=cfg.browser_channel,
                    args=launch_args,
                    proxy=proxy_settings(),
                )
                return await browser.new_context(
                    user_agent=random_user_agent(UA),
                    locale="en-IN",
                    viewport=viewport,
                )

            ctx = await with_chrome_fallback(
                _do_launch,
                platform="youtube",
                pw=pw,
                profile_dir=cfg.chrome_profile_dir,
                headless=cfg.headless,
                user_agent=random_user_agent(UA),
                locale="en-IN",
                proxy=proxy_settings(),
                viewport=viewport,
                extra_args=launch_args,
            )
            await ctx.add_init_script(_STEALTH)
            try:
                search_page = await ctx.new_page()
                try:
                    cards = await self._pw_search_videos(search_page)
                finally:
                    await search_page.close()

                for card in cards[: cfg.max_videos]:
                    vpage = await ctx.new_page()
                    try:
                        video = await self._pw_scrape_video(vpage, card)
                        if video and video.get("title"):
                            videos.append(video)
                    except Exception as exc:
                        _log.warning("event=youtube_pw_video_failed video_id=%s error=%s", card.get("video_id"), exc)
                        self.warnings.append(f"youtube:{card.get('video_id')}: {exc}")
                    finally:
                        try:
                            await vpage.close()
                        except Exception:
                            pass
                    await asyncio.sleep(random.uniform(0.8, 1.5))
            finally:
                try:
                    await ctx.close()
                except Exception:
                    pass

        return videos

    async def run(self) -> list[dict[str, Any]]:
        cfg = self.cfg
        self.mode = "api" if cfg.api_key else "playwright"
        _log.info(
            "event=youtube_engine_start mode=%s query=%r max_videos=%d max_comments=%d order=%s",
            self.mode,
            cfg.search_text,
            cfg.max_videos,
            cfg.max_comments_per_video,
            cfg.order,
        )
        videos = await (self._run_api() if cfg.api_key else self._run_playwright())
        _log.info(
            "event=youtube_engine_done mode=%s query=%r videos=%d comments=%d api_calls=%d",
            self.mode,
            cfg.search_text,
            len(videos),
            self.total_comments_fetched,
            self.api_calls,
        )
        return videos
