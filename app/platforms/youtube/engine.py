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

  const tracks = (((pr.captions || {}).playerCaptionsTracklistRenderer || {}).captionTracks) || [];
  const caption_tracks = tracks.map(t => ({
    language_code: t.languageCode || null,
    name: (t.name && (t.name.simpleText || (t.name.runs || []).map(r => r.text).join(''))) || null,
    kind: t.kind || null,
  }));

  return {
    caption_tracks,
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

# Comments through YouTube's own InnerTube ``/youtubei/v1/next`` endpoint, the
# same call the watch page makes when the comment section scrolls into view.
# It pages with continuation tokens, so it needs no scrolling and is not
# affected by lazy-loading or window focus (the cause of empty DOM scrapes).
_JS_INNERTUBE_COMMENTS = r"""
async ({ max, includeReplies, order, maxReplyThreads, maxReplyPages, maxRepliesPerThread }) => {
  // null / undefined = no limit.
  const lim = (v) => (v === null || v === undefined ? Infinity : v);
  max = lim(max);
  maxReplyThreads = lim(maxReplyThreads);
  maxReplyPages = lim(maxReplyPages);
  maxRepliesPerThread = lim(maxRepliesPerThread);
  const cfg = (window.ytcfg && window.ytcfg.data_) || {};
  const data = window.ytInitialData || {};
  const context = cfg.INNERTUBE_CONTEXT;
  if (!context) return { ok: false, error: 'innertube_context_missing', comments: [] };
  const key = cfg.INNERTUBE_API_KEY;
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));

  const post = async (body) => {
    const url = '/youtubei/v1/next?prettyPrint=false' + (key ? '&key=' + encodeURIComponent(key) : '');
    const r = await fetch(url, {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        'X-Youtube-Client-Name': String(cfg.INNERTUBE_CONTEXT_CLIENT_NAME || 1),
        'X-Youtube-Client-Version': cfg.INNERTUBE_CLIENT_VERSION || '',
      },
      body: JSON.stringify({ context, ...body }),
    });
    if (!r.ok) throw new Error('youtubei/next HTTP ' + r.status);
    return r.json();
  };

  // Depth-first search for the first continuationCommand.token in a subtree.
  const findToken = (root) => {
    const stack = [root];
    while (stack.length) {
      const o = stack.pop();
      if (!o || typeof o !== 'object') continue;
      if (o.continuationCommand && o.continuationCommand.token) return o.continuationCommand.token;
      const vals = Array.isArray(o) ? o : Object.values(o);
      for (let i = vals.length - 1; i >= 0; i--) stack.push(vals[i]);
    }
    return null;
  };
  const entityMap = (j) => {
    const m = {};
    for (const x of (((j.frameworkUpdates || {}).entityBatchUpdate || {}).mutations || [])) {
      const p = x.payload && x.payload.commentEntityPayload;
      if (p) m[p.key] = p;
    }
    return m;
  };
  const itemsOf = (j) => (j.onResponseReceivedEndpoints || []).flatMap(
    e => ((e.reloadContinuationItemsCommand || e.appendContinuationItemsAction || {}).continuationItems) || []
  );
  const toComment = (p, parentId) => {
    const pr = p.properties || {}, au = p.author || {}, tb = p.toolbar || {};
    const cmd = (au.channelCommand || {}).innertubeCommand || {};
    const chUrl = (((cmd.commandMetadata || {}).webCommandMetadata) || {}).url || null;
    return {
      comment_id: pr.commentId || null,
      parent_comment_id: parentId || null,
      text: (pr.content && pr.content.content) || '',
      author_name: au.displayName || null,
      author_channel_id: au.channelId || null,
      author_channel_url: chUrl,
      author_avatar: au.avatarThumbnailUrl || null,
      author_verified: !!au.isVerified,
      author_is_creator: !!au.isCreator,
      like_count: ((tb.likeCountNotliked || '').trim()) || tb.likeCountA11y || '0',
      reply_count: ((tb.replyCount || '').trim()) || '0',
      published_text: pr.publishedTime || null,
    };
  };

  // The comment section either holds a single continuation (comments load
  // lazily) or, on smaller videos, the first threads inline plus an optional
  // continuation. Only top-level items are inspected for the page token —
  // tokens nested inside a thread belong to that thread's replies.
  const sectionOf = (d) => {
    for (const c of ((((d.contents || {}).twoColumnWatchNextResults || {}).results || {}).results || {}).contents || []) {
      const isr = c.itemSectionRenderer;
      if (isr && isr.sectionIdentifier === 'comment-item-section') return isr.contents || [];
    }
    return null;
  };
  const threadKey = (it) => (((it.commentThreadRenderer || {}).commentViewModel || {}).commentViewModel || {}).commentKey;
  let disabled = false;
  let section = sectionOf(data);
  let initialEntities = entityMap(data);
  let inlineThreads = (section || []).filter(it => it.commentThreadRenderer);
  if (inlineThreads.length && !inlineThreads.some(it => initialEntities[threadKey(it)])) {
    // Inline threads without their comment payloads: ask for the watch-next
    // response again, which returns the section in its lazy (token) form.
    const videoId = ((window.ytInitialPlayerResponse || {}).videoDetails || {}).videoId
      || new URLSearchParams(location.search).get('v');
    try {
      const fresh = await post({ videoId });
      section = sectionOf(fresh) || section;
      initialEntities = entityMap(fresh);
      inlineThreads = (section || []).filter(it => it.commentThreadRenderer && initialEntities[threadKey(it)]);
    } catch (e) {
      inlineThreads = [];
    }
  }
  if (!section) return { ok: false, error: 'comment_section_missing', comments: [] };
  let token = null;
  for (const it of section) {
    if (it.continuationItemRenderer) token = findToken(it.continuationItemRenderer);
  }
  if (!token && !inlineThreads.length) {
    disabled = /turned off|disabled/i.test(JSON.stringify(section));
    return { ok: disabled, disabled, error: disabled ? null : 'comment_token_missing', comments: [] };
  }

  const out = [];
  const seen = new Set();
  let totalText = null, pages = 0, replyThreads = 0, error = null;
  // Inline threads arrive in "Top comments" order without a sort menu.
  let sorted = order !== 'time' || inlineThreads.length > 0;

  const fetchReplies = async (tok, parentId, budget) => {
    const res = [];
    const usedTokens = new Set();
    let t = tok, guard = 0;
    while (t && !usedTokens.has(t) && res.length < budget && guard < maxReplyPages) {
      usedTokens.add(t);
      guard++;
      const j = await post({ continuation: t });
      const ents = entityMap(j);
      t = null;
      const ordered = [];
      for (const it of itemsOf(j)) {
        const k = (it.commentViewModel && (it.commentViewModel.commentKey
          || (it.commentViewModel.commentViewModel || {}).commentKey)) || null;
        if (k && ents[k]) ordered.push(ents[k]);
        else if (it.continuationItemRenderer) t = findToken(it.continuationItemRenderer);
      }
      const list = ordered.length ? ordered
        : Object.values(ents).filter(p => ((p.properties || {}).replyLevel || 0) > 0);
      for (const p of list) {
        const c = toComment(p, parentId);
        if (!c.comment_id || seen.has(c.comment_id)) continue;
        seen.add(c.comment_id);
        res.push(c);
        if (res.length >= budget) break;
      }
      await sleep(120);
    }
    return res;
  };

  // Adds one page of thread items; returns the next-page token and, on the
  // first page in "time" order, the "Newest first" token.
  const processItems = async (items, ents) => {
    let next = null, sortToken = null;
    for (const it of items) {
      if (out.length >= max) break;
      if (it.commentsHeaderRenderer) {
        const h = it.commentsHeaderRenderer;
        totalText = ((h.countText || {}).runs || []).map(r => r.text).join('')
          || (h.commentsCount || {}).simpleText || totalText;
        if (!sorted) {
          const subs = ((h.sortMenu || {}).sortFilterSubMenuRenderer || {}).subMenuItems || [];
          const newest = subs.find(s => /newest/i.test(s.title || '')) || subs[1];
          sortToken = newest ? findToken(newest) : null;
        }
        continue;
      }
      const th = it.commentThreadRenderer;
      if (th) {
        const k = ((th.commentViewModel || {}).commentViewModel || {}).commentKey;
        const p = k && ents[k];
        if (!p) continue;
        const c = toComment(p, null);
        if (!c.comment_id || seen.has(c.comment_id)) continue;
        seen.add(c.comment_id);
        out.push(c);
        if (out.length >= max) break;
        if (includeReplies && th.replies && replyThreads < maxReplyThreads) {
          const rt = findToken(th.replies);
          if (rt) {
            replyThreads++;
            try {
              out.push(...(await fetchReplies(rt, c.comment_id, Math.min(maxRepliesPerThread, max - out.length))));
            } catch (e) { error = String(e); }
          }
        }
        continue;
      }
      if (it.continuationItemRenderer) next = findToken(it.continuationItemRenderer);
    }
    return { next, sortToken };
  };

  try {
    if (inlineThreads.length) {
      await processItems(section.filter(it => !it.continuationItemRenderer), initialEntities);
    }
    // No page cap: follow continuation tokens until the section ends. A token
    // seen twice would loop forever, so it stops the walk instead.
    const usedPageTokens = new Set();
    while (token && out.length < max && !usedPageTokens.has(token)) {
      usedPageTokens.add(token);
      const j = await post({ continuation: token });
      pages++;
      const r = await processItems(itemsOf(j), entityMap(j));
      token = r.next;
      if (!sorted) {
        // First page arrives in "Top comments" order; restart in "Newest first".
        sorted = true;
        if (r.sortToken) { token = r.sortToken; out.length = 0; seen.clear(); replyThreads = 0; }
      }
      await sleep(150);
    }
  } catch (e) {
    error = String(e);
  }
  return { ok: out.length > 0 || !error, disabled, error, total_text: totalText, pages, comments: out };
}
"""

# Opens the watch page's "Show transcript" engagement panel. A JS click works
# even while the button sits inside the collapsed description.
_JS_OPEN_TRANSCRIPT = r"""
() => {
  const btn = document.querySelector(
    'ytd-video-description-transcript-section-renderer button, button[aria-label="Show transcript" i]'
  );
  if (!btn) return false;
  btn.click();
  return true;
}
"""

_TRANSCRIPT_SEGMENT_SEL = "transcript-segment-view-model, ytd-transcript-segment-renderer"

_JS_TRANSCRIPT_SEGMENTS = r"""
() => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const segs = [];
  for (const el of document.querySelectorAll(
    'transcript-segment-view-model, ytd-transcript-segment-renderer'
  )) {
    const tsEl = el.querySelector('.ytwTranscriptSegmentViewModelTimestamp, .segment-timestamp');
    const txEl = el.querySelector('span.ytAttributedStringHost, .segment-text, yt-formatted-string.segment-text');
    const text = clean(txEl ? txEl.innerText || txEl.textContent : '');
    if (!text) continue;
    segs.push({ start: clean(tsEl ? tsEl.innerText || tsEl.textContent : ''), text });
  }
  const footer = document.querySelector(
    'ytd-transcript-footer-renderer yt-dropdown-menu #label-text, ytd-transcript-footer-renderer #label-text'
  );
  return { segments: segs, language_label: footer ? clean(footer.innerText) : null };
}
"""

_JS_CAPTION_TRACKS = r"""
() => {
  const pr = window.ytInitialPlayerResponse || {};
  const tracks = (((pr.captions || {}).playerCaptionsTracklistRenderer || {}).captionTracks) || [];
  return tracks.map(t => ({
    language_code: t.languageCode || null,
    name: (t.name && (t.name.simpleText || (t.name.runs || []).map(r => r.text).join(''))) || null,
    kind: t.kind || null,
  }));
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
    # None = no limit (the date range bounds the result); 0 comments disables them.
    max_videos: int | None = None
    max_comments_per_video: int | None = None
    order: str = "relevance"
    comment_order: str = "relevance"
    region_code: str | None = None
    relevance_language: str | None = None
    published_after: date | None = None
    published_before: date | None = None
    exclude_keywords: list[str] = field(default_factory=list)
    fetch_comments: bool = True
    include_replies: bool = True
    fetch_transcript: bool = True
    # Reply threads expanded per video, and replies kept per thread.
    # None = every thread / every reply (all reply pages are followed).
    max_reply_threads: int | None = None
    max_replies_per_thread: int | None = None
    # API mode: how many videos have their comments fetched at the same time.
    comment_concurrency: int = 4
    headless: bool = False
    browser_channel: str = "chrome"
    chrome_profile_dir: str | None = None
    nav_timeout_ms: int = 90_000


def _room(count: int, limit: int | None) -> bool:
    """True while ``count`` is below ``limit``; ``None`` means no limit."""
    return limit is None or count < limit


def _comments_off(cfg: YouTubeEngineConfig) -> bool:
    return not cfg.fetch_comments or cfg.max_comments_per_video == 0


def _api_error(status: int, raw: str) -> YouTubeAPIError:
    """YouTubeAPIError from an HTTP error status and its response body."""
    reason = None
    msg = f"YouTube API HTTP {status}"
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
    return YouTubeAPIError(msg, status_code=status, reason=reason)


def _default_http_get(url: str, timeout: int) -> dict[str, Any]:
    """Blocking urllib getter: used only when httpx is not installed."""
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
        raise _api_error(exc.code, raw) from exc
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
        # An injected getter (tests) is called as before; otherwise one shared
        # httpx.AsyncClient keeps connections alive across every API call.
        self._http_get = http_get
        self._client: Any = None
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
        if self._http_get is not None:
            return await asyncio.to_thread(self._http_get, url, self.cfg.timeout_seconds)
        client = self._get_client()
        if client is None:  # httpx not installed
            return await asyncio.to_thread(_default_http_get, url, self.cfg.timeout_seconds)
        try:
            resp = await client.get(url)
        except Exception as exc:  # httpx.HTTPError: timeout, connection reset...
            raise YouTubeAPIError(f"YouTube API request failed: {exc}") from exc
        if resp.status_code >= 400:
            raise _api_error(resp.status_code, resp.text)
        return resp.json()

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                import httpx
            except ImportError:
                return None
            self._client = httpx.AsyncClient(
                timeout=self.cfg.timeout_seconds,
                headers={"Accept": "application/json"},
                limits=httpx.Limits(max_connections=10, max_keepalive_connections=10),
            )
        return self._client

    async def _close_client(self) -> None:
        if self._client is not None:
            try:
                await self._client.aclose()
            finally:
                self._client = None

    # ── YouTube Data API v3 mode ─────────────────────────────────────────

    async def search_video_ids(self) -> list[str]:
        cfg = self.cfg
        excludes = [k.lower() for k in cfg.exclude_keywords if k]
        video_ids: list[str] = []
        seen: set[str] = set()
        page_token: str | None = None

        while _room(len(video_ids), cfg.max_videos):
            batch_size = 50 if cfg.max_videos is None else min(50, max(1, cfg.max_videos - len(video_ids)))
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
                if not _room(len(video_ids), cfg.max_videos):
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
        if _comments_off(cfg):
            return [], False

        limit = cfg.max_comments_per_video
        comments: list[dict[str, Any]] = []
        seen: set[str] = set()
        page_token: str | None = None
        part = "snippet,replies" if cfg.include_replies else "snippet"
        reply_threads = 0

        while _room(len(comments), limit):
            page_size = 100 if limit is None else min(100, max(1, limit - len(comments)))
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
                parsed_thread = parsing.parse_comment_thread(
                    thread, video_id, include_replies=cfg.include_replies
                )
                if not parsed_thread:
                    continue
                top, replies = parsed_thread[0], parsed_thread[1:]
                # commentThreads.list only carries up to 5 replies inline; when
                # a thread has more, read all of them from comments.list.
                if (
                    cfg.include_replies
                    and top["reply_count"] > len(replies)
                    and _room(reply_threads, cfg.max_reply_threads)
                ):
                    reply_threads += 1
                    try:
                        replies = await self.fetch_replies(video_id, top["comment_id"])
                    except YouTubeAPIError as exc:
                        self.warnings.append(f"youtube:{video_id}: replies of {top['comment_id']}: {exc}")
                if cfg.max_replies_per_thread is not None:
                    replies = replies[: cfg.max_replies_per_thread]
                for parsed in (top, *replies):
                    cid = parsed["comment_id"]
                    if not cid or cid in seen:
                        continue
                    seen.add(cid)
                    comments.append(parsed)
                    if not _room(len(comments), limit):
                        break
                if not _room(len(comments), limit):
                    break

            page_token = payload.get("nextPageToken")
            if not page_token:
                break

        return comments, False

    async def fetch_replies(self, video_id: str, parent_id: str) -> list[dict[str, Any]]:
        """Every reply to one comment, following all ``comments.list`` pages."""
        replies: list[dict[str, Any]] = []
        page_token: str | None = None
        while _room(len(replies), self.cfg.max_replies_per_thread):
            payload = await self._get_json(
                "comments",
                {
                    "part": "snippet",
                    "parentId": parent_id,
                    "maxResults": 100,
                    "textFormat": "plainText",
                    "pageToken": page_token,
                },
            )
            for item in payload.get("items") or []:
                if isinstance(item, dict) and item.get("id"):
                    replies.append(parsing.parse_reply_item(item, video_id, parent_id))
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
        return replies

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

        # Each video's comments are independent: fetch a few videos at once.
        sem = asyncio.Semaphore(max(1, cfg.comment_concurrency))

        async def _comments_for(video: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
            if _comments_off(cfg) or video.get("comment_count") == 0:
                return [], False
            async with sem:
                try:
                    return await self.fetch_comments(video["video_id"])
                except Exception as exc:
                    # Any failure (API error, malformed payload...) loses only
                    # this video's comments, never the videos already collected.
                    _log.warning(
                        "event=youtube_comments_failed video_id=%s error=%s",
                        video["video_id"],
                        exc,
                    )
                    self.warnings.append(f"youtube:{video['video_id']}: {exc}")
                    return [], False

        results = await asyncio.gather(*(_comments_for(v) for v in videos))
        for video, (comments, disabled) in zip(videos, results):
            video["comments"] = comments
            video["comments_disabled"] = disabled
            self.total_comments_fetched += len(comments)

        if cfg.fetch_transcript and videos:
            await self._api_mode_transcripts(videos)
        return videos

    async def _api_mode_transcripts(self, videos: list[dict[str, Any]]) -> None:
        """The Data API only serves captions to the video owner (OAuth), so in
        API mode transcripts are read from the public watch page in a browser.
        Isolated: a browser failure leaves the API results untouched."""
        try:
            async with async_playwright() as pw:
                ctx = await self._launch_context(pw)
                try:
                    for video in videos:
                        page = await ctx.new_page()
                        try:
                            await page.goto(video["url"], wait_until="domcontentloaded",
                                            timeout=self.cfg.nav_timeout_ms)
                            await page.wait_for_timeout(1800)
                            tracks = await page.evaluate(_JS_CAPTION_TRACKS) or []
                            video["transcript"] = await self._pw_fetch_transcript(
                                page, video["video_id"], tracks
                            )
                        except Exception as exc:
                            video["transcript"] = parsing.empty_transcript("error", str(exc)[:200])
                            self.warnings.append(f"youtube:{video['video_id']}: transcript: {exc}")
                        finally:
                            await page.close()
                finally:
                    await ctx.close()
        except Exception as exc:
            _log.warning("event=youtube_api_transcripts_failed error=%s", exc)
            self.warnings.append(f"youtube: transcripts unavailable: {exc}")
            for video in videos:
                video.setdefault("transcript", parsing.empty_transcript("error", str(exc)[:200]))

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
        out_of_range = 0
        stagnant = 0

        # No fixed number of scrolls: keep loading results until YouTube stops
        # returning new ones (or the configured max_videos is reached).
        while _room(len(collected), cfg.max_videos):
            cards = await page.evaluate(_JS_SEARCH_RESULTS) or []
            added = 0
            for card in cards:
                vid = parsing.extract_video_id_from_url(card.get("url"))
                if not vid or vid in seen:
                    continue
                seen.add(vid)
                added += 1
                title = (card.get("title") or "").lower()
                if excludes and any(k in title for k in excludes):
                    continue
                if not self._card_in_window(card):
                    out_of_range += 1
                    continue
                collected.append({**card, "video_id": vid})
                if not _room(len(collected), cfg.max_videos):
                    break
            stagnant = stagnant + 1 if added == 0 else 0
            if stagnant >= 3:
                break
            await page.evaluate("window.scrollBy(0, 1400)")
            await page.wait_for_timeout(1200)

        _log.info("event=youtube_pw_search_done query=%r videos=%d skipped_out_of_date_range=%d",
                  cfg.search_text, len(collected), out_of_range)
        return collected

    def _card_in_window(self, card: dict[str, Any]) -> bool:
        """Whether a search result's upload date ("2 years ago") falls in the
        job's date range. Results with no readable date are kept."""
        cfg = self.cfg
        if cfg.published_after is None and cfg.published_before is None:
            return True
        for text in card.get("meta") or []:
            iso = parsing.parse_relative_date(text)
            if iso:
                day = date.fromisoformat(iso)
                return (cfg.published_after is None or day >= cfg.published_after) and (
                    cfg.published_before is None or day <= cfg.published_before
                )
        return True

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

    async def _pw_scrape_comments(
        self, page: Page, video_id: str
    ) -> tuple[list[dict[str, Any]], bool, int | None]:
        """Return ``(comments, comments_disabled, total_comment_count)``.

        Uses YouTube's InnerTube comment endpoint first; the DOM scroll scraper
        is only a fallback when that endpoint is unavailable."""
        cfg = self.cfg
        if _comments_off(cfg):
            return [], False, None

        try:
            res = await page.evaluate(
                _JS_INNERTUBE_COMMENTS,
                {
                    # None is passed as null = no limit.
                    "max": cfg.max_comments_per_video,
                    "includeReplies": cfg.include_replies,
                    "order": cfg.comment_order,
                    "maxReplyThreads": cfg.max_reply_threads,
                    "maxReplyPages": None,  # follow every "Show more replies" page
                    "maxRepliesPerThread": cfg.max_replies_per_thread,
                },
            ) or {}
        except Exception as exc:
            res = {"ok": False, "error": str(exc), "comments": []}

        total = parsing.parse_compact_count(res.get("total_text"))
        if res.get("disabled"):
            self.warnings.append(f"youtube:{video_id}: comments disabled by uploader")
            return [], True, 0
        raw = res.get("comments") or []
        if res.get("error"):
            _log.info("event=youtube_innertube_comments_issue video_id=%s fetched=%d error=%s",
                      video_id, len(raw), res.get("error"))
        if raw:
            comments = [parsing.normalize_innertube_comment(video_id, c) for c in raw]
            if cfg.max_comments_per_video is not None:
                comments = comments[: cfg.max_comments_per_video]
            return comments, False, total
        if res.get("ok"):
            return [], False, total  # the video genuinely has no comments

        comments, disabled = await self._pw_scrape_comments_dom(page, video_id)
        return comments, disabled, total

    async def _pw_scrape_comments_dom(
        self, page: Page, video_id: str
    ) -> tuple[list[dict[str, Any]], bool]:
        """Fallback: scroll the watch page and read rendered comment threads."""
        cfg = self.cfg
        # Bring the comments section into view so YouTube lazy-loads it.
        for _ in range(8):
            try:
                await page.evaluate(
                    "() => { const c = document.querySelector('ytd-comments#comments, #comments');"
                    " if (c) c.scrollIntoView({block: 'start'}); else window.scrollBy(0, 900); }"
                )
            except Exception:
                await page.evaluate("window.scrollBy(0, 900)")
            await page.wait_for_timeout(1000)
            if await page.locator("ytd-comment-thread-renderer").count() > 0:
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
            await page.wait_for_selector("ytd-comment-thread-renderer", timeout=15_000)
        except Exception:
            self.warnings.append(f"youtube:{video_id}: comments section did not load")
            return [], False

        limit = cfg.max_comments_per_video
        last_count = 0
        stagnant = 0
        while True:  # scroll until no new threads load (or the limit is reached)
            count = await page.locator("ytd-comment-thread-renderer").count()
            if not _room(count, limit):
                break
            stagnant = stagnant + 1 if count <= last_count else 0
            # Slow pages can pause between batches: stop only after several
            # scrolls in a row load nothing, waiting longer after each one.
            if stagnant >= 4:
                break
            last_count = count
            await page.evaluate("window.scrollBy(0, 1400)")
            await page.wait_for_timeout(1100 + 900 * stagnant)

        if cfg.include_replies:
            try:
                reply_btns = page.locator("ytd-comment-thread-renderer #more-replies button, ytd-comment-thread-renderer #more-replies")
                total_btns = await reply_btns.count()
                if cfg.max_reply_threads is not None:
                    total_btns = min(total_btns, cfg.max_reply_threads)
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
                if not _room(len(comments), limit):
                    break

            if cfg.include_replies:
                if cfg.max_replies_per_thread is not None:
                    replies_raw = replies_raw[: cfg.max_replies_per_thread]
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
                        if not _room(len(comments), limit):
                            break
            if not _room(len(comments), limit):
                break

        return comments, False

    async def _pw_fetch_transcript(
        self, page: Page, video_id: str, caption_tracks: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Read the video's transcript from the watch page's transcript panel."""
        if not caption_tracks:
            return parsing.empty_transcript("no_captions")
        try:
            opened = await page.evaluate(_JS_OPEN_TRANSCRIPT)
        except Exception as exc:
            return parsing.empty_transcript("error", str(exc)[:200], caption_tracks)
        if not opened:
            return parsing.empty_transcript("transcript_button_missing", None, caption_tracks)
        try:
            await page.wait_for_selector(_TRANSCRIPT_SEGMENT_SEL, state="attached", timeout=15_000)
        except Exception:
            return parsing.empty_transcript("transcript_panel_empty", None, caption_tracks)

        # The panel renders in chunks; wait until the segment count settles.
        last = -1
        for _ in range(10):
            count = await page.locator(_TRANSCRIPT_SEGMENT_SEL).count()
            if count == last:
                break
            last = count
            await page.wait_for_timeout(500)

        raw = await page.evaluate(_JS_TRANSCRIPT_SEGMENTS) or {}
        transcript = parsing.build_transcript(
            raw.get("segments") or [], caption_tracks, raw.get("language_label")
        )
        _log.info("event=youtube_transcript video_id=%s available=%s segments=%d",
                  video_id, transcript["available"], transcript["segment_count"])
        return transcript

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

        comments, disabled, total = await self._pw_scrape_comments(page, vid)
        video["comments"] = comments
        video["comments_disabled"] = disabled
        if video.get("comment_count") is None and total is not None:
            video["comment_count"] = total
        self.total_comments_fetched += len(comments)

        if cfg.fetch_transcript:
            try:
                video["transcript"] = await self._pw_fetch_transcript(
                    page, vid, raw.get("caption_tracks") or []
                )
            except Exception as exc:
                video["transcript"] = parsing.empty_transcript("error", str(exc)[:200])
                self.warnings.append(f"youtube:{vid}: transcript: {exc}")

        _log.info(
            "event=youtube_pw_video_done video_id=%s views=%s likes=%s comments=%d/%s transcript=%s",
            vid,
            video.get("view_count"),
            video.get("like_count"),
            len(comments),
            video.get("comment_count"),
            (video.get("transcript") or {}).get("segment_count"),
        )
        return video

    async def _launch_context(self, pw):
        cfg = self.cfg
        launch_args = ["--disable-blink-features=AutomationControlled", "--start-maximized"]
        viewport = {"width": 1440, "height": 900}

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
        return ctx

    async def _run_playwright(self) -> list[dict[str, Any]]:
        cfg = self.cfg
        videos: list[dict[str, Any]] = []

        async with async_playwright() as pw:
            ctx = await self._launch_context(pw)
            try:
                search_page = await ctx.new_page()
                try:
                    cards = await self._pw_search_videos(search_page)
                finally:
                    await search_page.close()

                for card in cards:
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
            "event=youtube_engine_start mode=%s query=%r max_videos=%s max_comments=%s order=%s",
            self.mode,
            cfg.search_text,
            cfg.max_videos,
            cfg.max_comments_per_video,
            cfg.order,
        )
        try:
            videos = await (self._run_api() if cfg.api_key else self._run_playwright())
        finally:
            await self._close_client()
        _log.info(
            "event=youtube_engine_done mode=%s query=%r videos=%d comments=%d api_calls=%d",
            self.mode,
            cfg.search_text,
            len(videos),
            self.total_comments_fetched,
            self.api_calls,
        )
        return videos
