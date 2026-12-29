from __future__ import annotations

import asyncio
import random
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin, urlparse

from playwright.async_api import (
    BrowserContext,
    Error as PlaywrightError,
    Locator,
    Page,
    Response,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from app.core.config import settings
from app.core.exceptions import ScrapingError
from app.core.logging import get_logger
from app.platforms import net_routing
from app.platforms.browser import random_user_agent
from app.platforms.twitter.auth import ensure_authenticated, has_auth_cookies
from app.platforms.twitter.analysis import (
    account_post_counts,
    classify_account,
    engagement_rate,
    extract_brand,
    extract_price,
    extract_product_specs,
    product_relevance,
    review_category,
    sentiment,
)

_log = get_logger("twitter.engine")

_STEALTH = """
Object.defineProperty(Navigator.prototype, 'webdriver', { get: () => undefined, configurable: true, enumerable: true });
window.chrome = window.chrome || { runtime: {} };
"""

_GRAPHQL_BODY_TIMEOUT_S = 20.0
# Reply pages opened per post to collect replies to replies (each ~5-10 s).
_MAX_SUB_THREAD_VISITS = 20
# GraphQL caches keep everything X sends (sidebars and suggestions too), so
# they are bounded: past this many entries the least recently updated ones
# are dropped. Far above what one job needs (max_comments_per_post is 5000).
_MAX_GQL_TWEETS = 20_000
# Longest reply chain followed when checking a reply belongs to a post
# (matches mapper.thread_root).
_MAX_PARENT_WALK = 50
_MAX_GQL_USERS = 20_000


class _BoundedDict(OrderedDict):
    """dict that keeps at most ``max_items`` entries, dropping the least
    recently written one first; ``evicted`` counts the drops."""

    def __init__(self, max_items: int):
        super().__init__()
        self.max_items = max_items
        self.evicted = 0

    def __setitem__(self, key, value) -> None:
        if key in self:
            self.move_to_end(key)
        super().__setitem__(key, value)
        while len(self) > self.max_items:
            self.popitem(last=False)
            self.evicted += 1

_TWITTER_HOSTS = {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "t.co", "mobile.twitter.com"}


def _parse_twitter_date(raw: str | None) -> str | None:
    if not raw:
        return None
    for fmt in ("%a %b %d %H:%M:%S %z %Y",):
        try:
            return datetime.strptime(raw, fmt).astimezone(timezone.utc).isoformat()
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
    except ValueError:
        return None


def _normalize_external_url(raw: str | None) -> str | None:
    if not raw:
        return None
    candidate = raw.strip().rstrip(".,;:!?)")
    if not candidate or candidate.startswith(("@", "#", "/")):
        return None
    if not re.match(r"^https?://", candidate, re.I):
        if re.match(r"^[a-z0-9.-]+\.[a-z]{2,}(?:/\S*)?$", candidate, re.I):
            candidate = f"https://{candidate}"
        else:
            return None
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    if not host or host in _TWITTER_HOSTS or host.endswith(".twimg.com"):
        return None
    return candidate


async def _first_visible_locator(
    root: Page | Locator, selectors: tuple[str, ...], timeout_ms: int
) -> Locator | None:
    """The locator of the first selector (in priority order) that matches a
    visible element.

    All selectors are awaited together: X's new web UI dropped
    ``data-testid='tweet'``, and waiting for each selector in turn spent the
    whole timeout (90s for search) on the missing one before trying the next.
    """
    try:
        await root.locator(", ".join(selectors)).first.wait_for(
            state="visible", timeout=timeout_ms
        )
    except PlaywrightTimeoutError:
        return None
    for selector in selectors:
        locator = root.locator(selector)
        if await locator.count():
            return locator
    return None


def _parse_count(value: str | None) -> int | None:
    if not value:
        return None
    match = re.search(r"([\d,.]+)\s*([KMB])?", value, re.I)
    if not match:
        return None
    try:
        number = float(match.group(1).replace(",", ""))
    except ValueError:
        return None
    multiplier = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(
        (match.group(2) or "").upper(), 1
    )
    return int(number * multiplier)


def _visible_reply_text(full_text: str, display_range: Any) -> str:
    """Drop the leading "@user @user" reply prefix X hides in the app.

    ``display_text_range`` marks the visible part; only a prefix made purely of
    @mentions is removed, so post text is never cut."""
    text = full_text.strip()
    if not (isinstance(display_range, list) and display_range and isinstance(display_range[0], int)):
        return text
    start = display_range[0]
    prefix = full_text[:start]
    if start > 0 and re.fullmatch(r"(?:\s*@\w+)+\s*", prefix):
        return full_text[start:].strip()
    return text


def _first_not_none(*values: Any) -> Any:
    return next((value for value in values if value is not None), None)


def _gql_screen_name(user: dict[str, Any]) -> str:
    """@handle of a GraphQL User node (X moved it from ``legacy`` to ``core``)."""
    legacy = user.get("legacy") or {}
    core = user.get("core") or {}
    return str(legacy.get("screen_name") or core.get("screen_name") or "").strip()


_ENGAGEMENT_KEYS = ("comments", "reposts", "quotes", "likes", "bookmarks", "views")

_METRIC_RE = re.compile(
    r"([\d][\d,.]*\s*[KMB]?)\s+"
    r"(repl(?:y|ies)|reposts?|retweets?|quotes?|quote posts?|likes?|bookmarks?|views?)\b",
    re.I,
)


def _metrics_from_label(label: str) -> dict[str, int]:
    """Counts from X aria-labels, e.g. the action bar's
    "12 replies, 30 reposts, 451 likes, 9 bookmarks, 20482 views"."""
    metrics: dict[str, int] = {}
    for match in _METRIC_RE.finditer(label or ""):
        count = _parse_count(match.group(1))
        if count is None:
            continue
        kind = match.group(2).lower()
        key = (
            "comments" if kind.startswith("repl") else
            "quotes" if kind.startswith("quote") else
            "reposts" if kind.startswith(("repost", "retweet")) else
            "likes" if kind.startswith("like") else
            "bookmarks" if kind.startswith("bookmark") else
            "views"
        )
        metrics.setdefault(key, count)
    return metrics


def _merge_engagement_counts(
    dom_metrics: dict[str, int], graphql_metrics: dict[str, int], *, dom_is_complete: bool = False
) -> dict[str, int]:
    """Combine the counts X renders with the GraphQL payload counts.

    When the DOM action bar label was read (``dom_is_complete``) it is exactly
    what X displays for the post, so it wins; GraphQL only fills metrics the
    label does not carry. Otherwise GraphQL (exact integers) wins over the
    per-button labels, which X sometimes omits or abbreviates.
    """
    graphql_metrics = {k: v for k, v in graphql_metrics.items() if v is not None}
    if dom_is_complete:
        return {**graphql_metrics, **dom_metrics}
    merged = dict(dom_metrics)
    for key, value in graphql_metrics.items():
        # A stale payload's 0 must not erase a real count the page shows.
        if value == 0 and (merged.get(key) or 0) > 0:
            continue
        merged[key] = value
    return merged


_TWITTER_EPOCH_MS = 1288834974657


def _snowflake_time(post_id: str | int | None) -> str | None:
    """Exact UTC creation time encoded in an X post id (Snowflake).

    X's new web UI only shows a short date ("Dec 9"); the id carries the
    millisecond timestamp, so posts and replies keep a precise published_at.
    """
    try:
        value = int(str(post_id))
    except (TypeError, ValueError):
        return None
    if value < (1 << 22):
        return None
    millis = (value >> 22) + _TWITTER_EPOCH_MS
    return datetime.fromtimestamp(millis / 1000, tz=timezone.utc).isoformat().replace(
        "+00:00", "Z"
    )


# --- Undocumented public endpoint ----------------------------------------
# NOTE: this is the ONLY place in the Twitter scraper that does not use the
# logged-in browser / GraphQL flow. resolve_video_files() calls X's public
# embed endpoint (the one embedded tweets on other sites use) with a token
# reverse-engineered from X's embed widget (_syndication_token). Neither the
# endpoint nor the token is documented, so X can change or remove them
# without notice. Breakage is made visible, not silent: lookups are counted
# in run_meta (execution_meta.actual.video_url_resolution) and the job gets a
# warning when every lookup fails. If that warning starts appearing, check
# the endpoint and token here first. Only the media URLs depend on it: the
# post itself still comes from the normal flow, and a failed lookup leaves
# the post exactly as scraped (the video just cannot be transcribed).
_SYNDICATION_URL = "https://cdn.syndication.twimg.com/tweet-result"
_VIDEO_HOST = "video.twimg.com"


def _is_video_file(url: str | None) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    return host == _VIDEO_HOST or host.endswith(f".{_VIDEO_HOST}")


def _syndication_token(post_id: str) -> str:
    """Token X's embed widget sends with tweet-result (reverse-engineered,
    undocumented; see the note above _SYNDICATION_URL):
    ``((id / 1e15) * Math.PI).toString(36).replace(/(0+|\\.)/g, '')``."""
    value = (int(post_id) / 1e15) * 3.141592653589793
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    whole, frac = int(value), value - int(value)
    text = ""
    while whole:
        whole, rem = divmod(whole, 36)
        text = digits[rem] + text
    text = (text or "0") + "."
    for _ in range(11):
        frac *= 36
        digit = int(frac)
        text += digits[digit]
        frac -= digit
    return re.sub(r"(0+|\.)", "", text)


async def resolve_video_files(posts: list[dict[str, Any]]) -> dict[str, int]:
    """Replace video poster images with the real mp4 files.

    When X's GraphQL response for a post is not captured, the page only plays
    the video as a ``blob:`` stream, so the scraper can keep just the poster
    image (pbs.twimg.com). That is not a video file and cannot be
    transcribed. For those posts the mp4 variants are read from X's public
    embed endpoint (the one embedded tweets use; undocumented, see the note
    above _SYNDICATION_URL). Posts it cannot resolve are left as they were.
    Returns counts: attempted, resolved, failed (request/response errors) and
    no_video_found (answered, but without an mp4).
    """
    import httpx

    pending = [
        post for post in posts
        if post.get("post_id")
        and post.get("videos")
        and not all(_is_video_file(url) for url in post["videos"])
    ]
    stats = {"attempted": len(pending), "resolved": 0, "failed": 0, "no_video_found": 0}
    if not pending:
        return stats

    async def fetch(client: httpx.AsyncClient, post: dict[str, Any]) -> str:
        post_id = str(post["post_id"])
        try:
            resp = await client.get(
                _SYNDICATION_URL,
                params={"id": post_id, "token": _syndication_token(post_id), "lang": "en"},
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 - best effort, post keeps its poster
            _log.warning(
                "event=twitter_video_resolve_failed post_id=%s error=%s", post_id, exc
            )
            return "failed"
        files: list[tuple[str, str | None]] = []
        for item in data.get("mediaDetails") or []:
            if item.get("type") != "video":
                continue
            mp4s = [
                v for v in (item.get("video_info") or {}).get("variants") or []
                if v.get("content_type") == "video/mp4" and _is_video_file(v.get("url"))
            ]
            if mp4s:
                best = max(mp4s, key=lambda v: v.get("bitrate") or 0)
                files.append((best["url"], item.get("media_url_https")))
        if not files:
            return "no_video_found"
        posters = [url for url in post["videos"] if not _is_video_file(url)]
        kept = [url for url in post["videos"] if _is_video_file(url)]
        post["videos"] = list(dict.fromkeys([*kept, *(url for url, _ in files)]))
        # Point the matching media entries at the mp4, keeping the poster as
        # the thumbnail.
        file_iter = iter(files)
        for media in post.get("media") or []:
            if media.get("media_type") == "video" and media.get("url") in posters:
                url, thumb = next(file_iter, (None, None))
                if url is None:
                    break
                media["thumbnail_url"] = media.get("url") or thumb
                media["url"] = url
        return "resolved"

    sem = asyncio.Semaphore(4)

    async def guarded(client: httpx.AsyncClient, post: dict[str, Any]) -> str:
        async with sem:
            return await fetch(client, post)

    async with httpx.AsyncClient(
        timeout=20, headers={"User-Agent": random_user_agent()}, follow_redirects=True
    ) as client:
        results = await asyncio.gather(*(guarded(client, p) for p in pending))
    for outcome in results:
        stats[outcome] += 1
    return stats


def _legacy_view(node: dict[str, Any]) -> dict[str, Any]:
    """The tweet's ``legacy`` block, completed from X's newer GraphQL shape.

    Newer responses (api.x.com ``TweetResultByRestId``/``SearchByRawQuery``)
    keep only ``conversation_id_str``/``lang`` in ``legacy`` and move counts
    to ``counts``, text/time to ``details`` and media to ``media_entities2``.
    Values already in ``legacy`` win.
    """
    legacy = dict(node.get("legacy") or {})
    for key, value in (node.get("counts") or {}).items():
        legacy.setdefault(key, value)
    details = node.get("details") or {}
    for key in ("full_text", "display_text_range", "created_at_ms",
                "in_reply_to_status_id_str", "conversation_id_str"):
        if details.get(key) is not None:
            legacy.setdefault(key, details[key])
    media2 = node.get("media_entities2")
    if media2 and not (legacy.get("extended_entities") or {}).get("media"):
        legacy["extended_entities"] = {"media": media2}
    return legacy


# Reads every post rendered by X's new web UI (2026-12) in one pass. Posts are
# ``<article>`` elements without data-testid; each sits in a wrapper carrying
# ``data-href="/user/status/<id>"`` whose ``border-b`` class marks the last
# entry of a thread group. On a post page, unrelated suggestions follow a
# "Discover more" heading.
_NEW_UI_SNAPSHOT_JS = r"""
() => {
  if (!document.querySelector('[data-post-avatar]')) return null;
  const disc = document.evaluate(
    "//*[normalize-space(text())='Discover more']", document, null,
    XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue;
  const statusRe = /^\/([A-Za-z0-9_]{1,15})\/status\/(\d+)$/;
  const out = [];
  for (const article of document.querySelectorAll('article')) {
    if (article.parentElement && article.parentElement.closest('article')) continue;
    const wrapper = article.closest('[data-href]');
    let match = wrapper ? (wrapper.getAttribute('data-href') || '').match(statusRe) : null;
    const timeLink = article.querySelector('a[id$="-time"][href*="/status/"]');
    if (!match && timeLink) match = (timeLink.getAttribute('href') || '').match(statusRe);
    if (!match) {
      for (const a of article.querySelectorAll('a[href*="/status/"]')) {
        const m = (a.getAttribute('href') || '').match(statusRe);
        if (m) { match = m; break; }
      }
    }
    const afterDiscover = disc ? !!(disc.compareDocumentPosition(article) & Node.DOCUMENT_POSITION_FOLLOWING) : false;
    if (!match) { out.push({ad: true, after_discover: afterDiscover}); continue; }
    const author = article.querySelector('[id$="-author"]');
    const nameEl = author ? author.querySelector('a div[dir]') : null;
    const textEl = article.querySelector('[id$="-text"]');
    const counts = article.querySelector('[id$="-counts"][aria-label]');
    const media = Array.from(article.querySelectorAll('img[src*="pbs.twimg.com/media"]'));
    const videos = Array.from(article.querySelectorAll('video'));
    const own = (article.innerText || '');
    const head = wrapper ? (wrapper.innerText || '').split('\n').slice(0, 2).join(' ') : '';
    // "Replying to @x" marks a reply, but the post page also nests a
    // collapsed (inert) reply composer saying "Replying to @<author>".
    const clone = article.cloneNode(true);
    clone.querySelectorAll('[inert]').forEach(el => el.remove());
    const replyMatch = (clone.textContent || '').match(/Replying to\s*@([A-Za-z0-9_]{1,15})/);
    const replyingTo = !!replyMatch && replyMatch[1].toLowerCase() !== match[1].toLowerCase();
    out.push({
      ad: false,
      post_id: match[2],
      handle: match[1],
      name: nameEl ? (nameEl.innerText || '').trim() : null,
      verified: !!(author && author.querySelector('[aria-label*="Verified"]')),
      text: textEl ? (textEl.innerText || '').trim() : '',
      counts_label: counts ? counts.getAttribute('aria-label') : null,
      // With every count at zero X renders no counts group, but each action
      // button still says "0 Replies. Reply", "0 reposts. Repost", ...
      action_label: Array.from(article.querySelectorAll('button[aria-label]'))
        .map(b => b.getAttribute('aria-label') || '')
        .filter(l => /^\d[\d,.]*\s*[KMB]?\s+(repl|repost|retweet|quote|like|bookmark|view)/i.test(l))
        .join(', ') || null,
      images: media.map(n => n.src).filter(Boolean),
      alts: media.map(n => n.alt).filter(a => a && a !== 'Image'),
      videos: videos.map(v => {
        const s = v.currentSrc || v.src || '';
        return (s && !s.startsWith('blob:')) ? s : (v.poster || '');
      }).filter(Boolean),
      links: Array.from(article.querySelectorAll('a[href]')).map(a => ({
        href: a.href || '', text: (a.innerText || '').trim(),
        title: (a.getAttribute('title') || '').trim()})),
      replying_to: replyingTo,
      reposted: /\breposted\b/i.test(head),
      promoted: /(^|\n)\s*(Ad|Promoted)\s*($|\n)/.test(own),
      thread_end: wrapper ? /(^|\s)border-b(\s|$)/.test(wrapper.className || '') : true,
      after_discover: afterDiscover,
    });
  }
  return out;
}
"""


def _profile_counts_from_links(links: list[dict[str, str]], handle: str) -> dict[str, int | None]:
    follower_count = None
    following_count = None
    posts_count = None
    normalized_handle = handle.casefold()
    for link in links:
        parts = link.get("path", "").strip("/").casefold().split("/")
        text = link.get("text") or ""
        label = link.get("label") or ""
        if len(parts) == 1 and parts[0] == normalized_handle and "post" in (
            text or label
        ).casefold():
            posts_count = _parse_count(text) or _parse_count(label)
        elif len(parts) == 2 and parts[0] == normalized_handle:
            if parts[1] in {"followers", "verified_followers"}:
                follower_count = _parse_count(text) or _parse_count(label)
            elif parts[1] == "following":
                following_count = _parse_count(text) or _parse_count(label)
    return {
        "follower_count": follower_count,
        "following_count": following_count,
        "posts_count": posts_count,
    }


class TwitterSessionError(ScrapingError):
    """The X session itself stopped working (logged out, account locked or
    suspended): every further page would fail the same way, so the job stops
    instead of reporting each post as unavailable."""


# URLs X redirects to when the session is gone or the account is restricted.
_SESSION_LOST_URL_MARKERS = (
    "/i/flow/login", "/login", "/account/access", "/account/suspended", "/i/flow/consent",
)


@dataclass(frozen=True)
class TwitterEngineConfig:
    search_text: str
    search_product: str
    search_brand: str | None
    search_category: str | None
    search_keywords: list[str]
    product_aliases: list[str]
    min_relevance_score: float
    max_products: int
    max_pages: int
    search_tab: str
    start_date: date
    end_date: date
    exclude_keywords: list[str]
    include_images: bool
    include_videos: bool
    include_engagement: bool
    include_product_urls: bool
    include_comments: bool
    max_comments_per_post: int
    include_reviews: bool
    include_sentiment_analysis: bool
    filter_unrelated_tweets: bool
    filter_unrelated_replies: bool
    collect_commenter_profiles: bool
    collect_author_followers: bool
    collect_verified_status: bool
    calculate_engagement_rate: bool
    detect_influencer: bool
    scrape_account_details: bool
    influencer_min_followers: int
    base_url: str
    headless: bool
    browser_channel: str
    profile_dir: str
    nav_timeout_ms: int
    captcha_wait_seconds: int
    max_retries: int = 3
    min_delay_seconds: float = 1.5
    max_delay_seconds: float = 3.5
    include_product_specs: bool = True
    # The orchestrator's job_id, so a CAPTCHA/login-challenge pause is
    # attributable to a job in app/captcha/'s operator-facing challenge list.
    job_id: str = ""
    min_price: float | None = None
    max_price: float | None = None
    currency: str | None = None
    require_price: bool = False
    target_accounts: list[str] = field(default_factory=list)
    include_quote_tweets: bool = False
    # The job this engine runs for; lets long waits (manual X sign-in) stop
    # when the job is cancelled. None outside a job.
    run_id: str | None = None


class TwitterEngine:
    def __init__(self, config: TwitterEngineConfig):
        self.cfg = config
        self.warnings: list[str] = []
        self._gql_tweets: dict[str, dict[str, Any]] = _BoundedDict(_MAX_GQL_TWEETS)
        self._gql_users: dict[str, dict[str, Any]] = _BoundedDict(_MAX_GQL_USERS)
        self._graphql_tasks: set[asyncio.Task] = set()
        # GraphQL responses that arrived too late or never finished; reported
        # in the run metadata so missing data is visible, not silent.
        self.graphql_stats = {
            "responses_ingested": 0,
            "body_timeouts": 0,
            "unreadable_bodies": 0,
            "flush_waits_timed_out": 0,
            "cancelled_at_close": 0,
        }
        self.relevance_stats = {
            "evaluated": 0,
            "accepted": 0,
            "rejected": 0,
            "rejection_samples": [],
        }
        self.reply_collection_stats = {
            "collected": 0,
            "conversation_mismatch": 0,
            "conversation_id_missing": 0,
            "duplicates": 0,
            "mismatch_samples": [],
        }
        # Posts the search listed but dropped before the relevance filter.
        self.search_stats = {
            "posts_seen": 0,
            "replies": 0,
            "reposts": 0,
            "quotes": 0,
            "promoted": 0,
        }
        # Wall-clock seconds per phase, reported in the job's run metadata.
        self.timings: dict[str, float] = {}
        # Commenter profile pages opened this run (see _commenter_profile).
        self._commenter_profile_visits = 0
        self.commenter_profile_stats = {
            "from_reply_data": 0,
            "pages_opened": 0,
            "skipped_over_cap": 0,
            "page_cap_per_job": self._MAX_COMMENTER_PROFILE_VISITS,
        }
        # Set once a 401/403 was checked and the session was still valid.
        self._session_verified = False

    def _max_retries(self) -> int:
        return max(1, getattr(self.cfg, "max_retries", 3))

    def _pacing_delay(self) -> float:
        # getattr with a fallback, not direct attribute access: some tests
        # build self.cfg as a bare SimpleNamespace with only the fields that
        # one test needs set.
        lo = getattr(self.cfg, "min_delay_seconds", 1.5)
        hi = getattr(self.cfg, "max_delay_seconds", 3.5)
        return random.uniform(lo, hi)

    def _cancel_check(self):
        run_id = getattr(self.cfg, "run_id", None)
        if not run_id:
            return None
        from app.orchestrator.cancellation import is_cancel_requested

        async def check() -> bool:
            return await is_cancel_requested(run_id)

        return check

    def _mark_phase(self, phase: str, started: float) -> None:
        elapsed = time.monotonic() - started - sum(self.timings.values())
        self.timings[phase] = round(elapsed, 1)
        _log.info("event=twitter_phase_done phase=%s seconds=%.1f", phase, elapsed)

    def _count_non_original(self, post: dict[str, Any]) -> None:
        if post.get("is_promoted"):
            self.search_stats["promoted"] += 1
        elif post.get("is_retweet"):
            self.search_stats["reposts"] += 1
        elif post.get("is_quote_tweet"):
            self.search_stats["quotes"] += 1
        else:
            self.search_stats["replies"] += 1

    async def _goto_with_retry(self, page: Page, url: str, tweet_id: str | None = None) -> Response | None:
        last_error: PlaywrightError | None = None
        attempts = self._max_retries()
        for attempt in range(attempts):
            try:
                response = await page.goto(url, wait_until="domcontentloaded")
                if response and response.status == 429:
                    _log.warning(
                        "event=twitter_rate_limited tweet_id=%s attempt=%d url=%s",
                        tweet_id or "search",
                        attempt + 1,
                        url,
                    )
                    if attempt < attempts - 1:
                        await asyncio.sleep(random.uniform(2, 5))
                        continue
                    raise ScrapingError(
                        f"X rate-limited tweet {tweet_id or 'search'} after {attempts} attempts."
                    )
                if response and response.status >= 500:
                    if attempt < attempts - 1:
                        _log.warning(
                            "event=twitter_http_retry tweet_id=%s attempt=%d status=%d",
                            tweet_id or "search",
                            attempt + 1,
                            response.status,
                        )
                        await asyncio.sleep(random.uniform(2, 5))
                        continue
                    raise ScrapingError(
                        f"X returned HTTP {response.status} for tweet {tweet_id or 'search'} after {attempts} attempts."
                    )
                if response and response.status in {401, 403}:
                    await self._raise_if_session_lost(page, response.status)
                if response and response.status in {401, 403, 404}:
                    raise ScrapingError(
                        f"X returned HTTP {response.status}; tweet {tweet_id or 'search'} is unavailable."
                    )
                current_url = (getattr(page, "url", "") or "").casefold()
                if "/i/flow/login" in current_url or current_url.rstrip("/").endswith("/login"):
                    raise TwitterSessionError(
                        f"X displayed a login wall while loading tweet {tweet_id or 'search'}; "
                        "the X session is no longer logged in. Re-authenticate with "
                        "`python -m app.platforms.twitter.auth`."
                    )
                return response
            except PlaywrightError as exc:
                last_error = exc
                _log.warning(
                    "event=twitter_navigation_retry tweet_id=%s attempt=%d error=%s",
                    tweet_id or "search",
                    attempt + 1,
                    exc,
                )
                if attempt < attempts - 1:
                    await asyncio.sleep(random.uniform(2, 5))
        if last_error is not None:
            raise last_error
        return None

    async def _raise_if_session_lost(self, page: Page, status: int) -> None:
        """A 401/403 means either this tweet is restricted (deleted,
        protected, withheld) or the session itself was dropped or blocked.
        Tell them apart once: if the session is gone, stop the whole job with
        one clear error instead of a warning per post."""
        url = (getattr(page, "url", "") or "").casefold()
        reason = None
        if any(marker in url for marker in _SESSION_LOST_URL_MARKERS):
            reason = f"X redirected to {url}"
        else:
            ctx = getattr(page, "context", None)
            if ctx is not None and not await has_auth_cookies(ctx, self.cfg.base_url):
                reason = "the auth_token cookie is gone"
            elif ctx is not None and not self._session_verified:
                reason = await self._probe_session(ctx)
                if reason is None:
                    self._session_verified = True
        if reason:
            _log.error("event=twitter_session_lost status=%d reason=%s", status, reason)
            raise TwitterSessionError(
                f"X returned HTTP {status} and the X session is no longer valid ({reason}). "
                "The account may be logged out, locked or suspended; re-authenticate with "
                "`python -m app.platforms.twitter.auth`."
            )

    async def _probe_session(self, ctx) -> str | None:
        """Open the home timeline in a separate tab: it only loads for a
        working session. Returns why the session is unusable, or None."""
        probe = None
        try:
            probe = await ctx.new_page()
            response = await probe.goto(
                f"{self.cfg.base_url.rstrip('/')}/home", wait_until="domcontentloaded"
            )
            await probe.wait_for_timeout(1500)
            url = (probe.url or "").casefold()
            if any(marker in url for marker in _SESSION_LOST_URL_MARKERS):
                return f"the home timeline redirected to {url}"
            if response is not None and response.status in {401, 403}:
                return f"the home timeline returned HTTP {response.status}"
            return None
        except PlaywrightError as exc:
            # Network trouble is not proof the session is gone.
            _log.warning("event=twitter_session_probe_failed error=%s", exc)
            return None
        finally:
            if probe is not None:
                try:
                    await probe.close()
                except PlaywrightError:
                    pass

    def _attach_graphql_listener(self, page: Page) -> None:
        if not hasattr(page, "on"):
            return

        async def _on_response(response: Response) -> None:
            url = response.url or ""
            # Only X's GraphQL data endpoints carry posts/replies/users: the
            # older x.com/i/api/graphql/... and the newer api.x.com/graphql/...
            # (SearchByRawQuery, TweetResultByRestId, ...). Endpoints such as
            # /1.1/graphql/viewer_context.json return an empty body.
            if "/i/api/graphql/" not in url and "api.x.com/graphql/" not in url:
                return
            if response.status != 200:
                return
            content_type = ""
            try:
                content_type = (response.headers or {}).get("content-type", "")
            except Exception:
                pass
            if content_type and "json" not in content_type.lower():
                return
            try:
                # A streamed/long-lived response never finishes its body; an
                # unbounded wait here stalled whole jobs for 30+ minutes.
                payload = await asyncio.wait_for(
                    response.json(), timeout=_GRAPHQL_BODY_TIMEOUT_S
                )
            except asyncio.TimeoutError:
                self.graphql_stats["body_timeouts"] += 1
                _log.info("event=twitter_graphql_body_timeout url=%s", url)
                return
            except Exception as exc:
                self.graphql_stats["unreadable_bodies"] += 1
                # Empty / truncated bodies happen (navigation away, 204-like
                # replies); nothing to ingest, not an error worth a warning.
                _log.debug(
                    "event=twitter_graphql_parse_skipped url=%s error=%s",
                    url,
                    exc,
                )
                return
            self._ingest_graphql_node(payload)
            self.graphql_stats["responses_ingested"] += 1

        def _schedule_response(response: Response) -> None:
            task = asyncio.create_task(_on_response(response))
            self._graphql_tasks.add(task)
            task.add_done_callback(self._graphql_tasks.discard)

        page.on("response", _schedule_response)

    async def _flush_graphql_responses(self, timeout_s: float = 5.0) -> None:
        """Let in-flight GraphQL responses be ingested, waiting at most
        ``timeout_s``. A response still downloading after that keeps running
        in the background and is ingested when it completes."""
        await asyncio.sleep(0)
        pending = tuple(self._graphql_tasks)
        if pending:
            _done, still_pending = await asyncio.wait(pending, timeout=timeout_s)
            if still_pending:
                self.graphql_stats["flush_waits_timed_out"] += 1
                _log.info(
                    "event=twitter_graphql_flush_timeout pending=%d", len(still_pending)
                )

    async def _cancel_graphql_tasks(self) -> None:
        """Stop responses still downloading when the browser closes: their
        data can no longer be used, and leaving them would end as 'Task was
        destroyed but it is pending' noise or errors on a closed page."""
        pending = [task for task in self._graphql_tasks if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
            self.graphql_stats["cancelled_at_close"] += len(pending)

    def _ingest_graphql_node(self, node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                self._ingest_graphql_node(item)
            return
        if not isinstance(node, dict):
            return

        typename = node.get("__typename")
        if typename == "User" or (
            isinstance(node.get("legacy"), dict)
            and "screen_name" in node["legacy"]
            and "followers_count" in node["legacy"]
        ):
            self._ingest_gql_user(node)

        if typename == "Tweet" or (
            isinstance(node.get("legacy"), dict)
            and "full_text" in node["legacy"]
            and node.get("rest_id")
        ):
            self._ingest_gql_tweet(node)

        for value in node.values():
            if isinstance(value, (dict, list)):
                self._ingest_graphql_node(value)

    def _ingest_gql_user(self, node: dict[str, Any]) -> None:
        legacy = node.get("legacy") or {}
        core = node.get("core") or {}
        handle = _gql_screen_name(node)
        if not handle:
            return
        website = None
        url_entities = ((legacy.get("entities") or {}).get("url") or {}).get("urls") or []
        if url_entities and isinstance(url_entities[0], dict):
            website = url_entities[0].get("expanded_url") or url_entities[0].get("url")
        if not website:
            website = legacy.get("url")
        prof = node.get("professional") or {}
        prof_cats = [c.get("name") for c in (prof.get("category") or []) if isinstance(c, dict) and c.get("name")]
        location = legacy.get("location")
        if not location and isinstance(node.get("location"), dict):
            location = node["location"].get("location")
        avatar = (
            legacy.get("profile_image_url_https")
            or (node.get("avatar") or {}).get("image_url")
            or ""
        )
        verification = node.get("verification") or {}
        # X moved user counts out of ``legacy`` into ``relationship_counts`` /
        # ``tweet_counts`` (exact integers); read both shapes.
        relationship = node.get("relationship_counts") or {}
        tweet_counts = node.get("tweet_counts") or {}
        user_data = {
            "user_id": str(node.get("rest_id")) if node.get("rest_id") else None,
            "username": handle,
            "display_name": legacy.get("name") or core.get("name"),
            "profile_url": f"{self.cfg.base_url.rstrip('/')}/{handle}",
            "bio": legacy.get("description") or (node.get("profile_bio") or {}).get("description"),
            "follower_count": _first_not_none(
                legacy.get("followers_count"), relationship.get("followers")
            ),
            "following_count": _first_not_none(
                legacy.get("friends_count"), relationship.get("following")
            ),
            "posts_count": _first_not_none(
                legacy.get("statuses_count"), tweet_counts.get("tweets")
            ),
            "location": location or None,
            "website": website,
            "joined_at": _parse_twitter_date(legacy.get("created_at") or core.get("created_at")),
            "is_verified": bool(
                node.get("is_blue_verified")
                or legacy.get("verified")
                or verification.get("verified")
            ),
            "verified_type": legacy.get("verified_type") or verification.get("verified_type"),
            "professional_category": prof_cats[0] if prof_cats else None,
            "profile_image_url": avatar.replace("_normal.", "_400x400.") or None,
            "profile_banner_url": legacy.get("profile_banner_url"),
        }
        existing = self._gql_users.get(handle.casefold()) or {}
        merged = {**existing, **{k: v for k, v in user_data.items() if v is not None}}
        self._gql_users[handle.casefold()] = merged

    def _ingest_gql_tweet(self, node: dict[str, Any]) -> None:
        tweet_id = str(node.get("rest_id") or "").strip()
        legacy = _legacy_view(node)
        if not tweet_id:
            tweet_id = str(legacy.get("id_str") or "").strip()
        if not tweet_id:
            return

        note_text = (
            ((node.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {}
        ).get("text")
        text = (note_text or legacy.get("full_text") or "").strip()
        if not note_text:
            text = _visible_reply_text(legacy.get("full_text") or "", legacy.get("display_text_range"))

        user_result = ((node.get("core") or {}).get("user_results") or {}).get("result") or {}
        if isinstance(user_result, dict) and user_result:
            self._ingest_gql_user(user_result)
        user_legacy = user_result.get("legacy") or {}
        user_core = user_result.get("core") or {}
        author_handle = _gql_screen_name(user_result) or None
        author_name = (user_legacy.get("name") or user_core.get("name") or "").strip() or None
        author_user_id = str(user_result.get("rest_id")) if user_result.get("rest_id") else None
        author_followers = _first_not_none(
            user_legacy.get("followers_count"),
            (user_result.get("relationship_counts") or {}).get("followers"),
        )

        images: list[str] = []
        videos: list[str] = []
        gifs: list[str] = []
        media_items: list[dict[str, Any]] = []
        media_alt_texts: list[str] = []
        media_list = (legacy.get("extended_entities") or legacy.get("entities") or {}).get("media") or []
        for item in media_list:
            if not isinstance(item, dict):
                continue
            mtype = item.get("type")
            alt_text = item.get("ext_alt_text") or item.get("alt_text")
            if alt_text:
                media_alt_texts.append(str(alt_text))
            thumbnail_url = item.get("media_url_https")
            if mtype == "photo":
                if thumbnail_url:
                    images.append(thumbnail_url)
                    media_items.append(
                        {"media_type": "image", "url": thumbnail_url, "thumbnail_url": None}
                    )
            elif mtype in {"video", "animated_gif"}:
                variants = (item.get("video_info") or {}).get("variants") or []
                mp4s = [v for v in variants if isinstance(v, dict) and v.get("content_type") == "video/mp4" and v.get("url")]
                if mp4s:
                    mp4s.sort(key=lambda v: v.get("bitrate") or 0, reverse=True)
                    media_url = mp4s[0]["url"]
                else:
                    media_url = thumbnail_url
                if media_url:
                    if mtype == "animated_gif":
                        gifs.append(media_url)
                    else:
                        videos.append(media_url)
                    media_items.append(
                        {
                            "media_type": "gif" if mtype == "animated_gif" else "video",
                            "url": media_url,
                            "thumbnail_url": thumbnail_url,
                        }
                    )

        product_urls: list[str] = []
        for url_obj in (legacy.get("entities") or {}).get("urls") or []:
            if isinstance(url_obj, dict):
                expanded = _normalize_external_url(url_obj.get("expanded_url") or url_obj.get("url"))
                if expanded:
                    product_urls.append(expanded)

        views = node.get("views")
        views_raw = views.get("count") if isinstance(views, dict) else None
        views_count = _parse_count(str(views_raw)) if views_raw is not None else None
        if views_count is None:
            for key in ("view_count", "views_count"):
                views_raw = legacy.get(key)
                views_count = _parse_count(str(views_raw)) if views_raw is not None else None
                if views_count is not None:
                    break
        # X's displayed "Reposts" count is retweets + quote posts (verified
        # against the action bar), so the same sum is used here.
        reposts = None
        if legacy.get("retweet_count") is not None:
            reposts = int(legacy["retweet_count"]) + int(legacy.get("quote_count") or 0)
        engagement = {
            "likes": legacy.get("favorite_count"),
            "comments": legacy.get("reply_count"),
            "reposts": reposts,
            "quotes": legacy.get("quote_count"),
            "views": views_count,
            "bookmarks": legacy.get("bookmark_count"),
        }
        engagement = {k: v for k, v in engagement.items() if v is not None}
        # "Who can reply" restriction: X still shows the post but limits replies.
        comments_disabled = bool(
            legacy.get("conversation_control") or node.get("conversation_control")
        ) if ("full_text" in legacy) else None

        tweet_data = {
            "post_id": tweet_id,
            "text": text,
            "published_at": (
                _parse_twitter_date(legacy.get("created_at"))
                or (
                    datetime.fromtimestamp(int(legacy["created_at_ms"]) / 1000, tz=timezone.utc)
                    .isoformat().replace("+00:00", "Z")
                    if legacy.get("created_at_ms") else None
                )
            ),
            "author_name": author_name,
            "author_handle": author_handle,
            "author_user_id": author_user_id,
            "author_followers": author_followers,
            "comments_disabled": comments_disabled,
            "author_following_count": _first_not_none(user_legacy.get("friends_count"), (user_result.get("relationship_counts") or {}).get("following")),
            "author_posts_count": _first_not_none(user_legacy.get("statuses_count"), (user_result.get("tweet_counts") or {}).get("tweets")),
            "in_reply_to_status_id": legacy.get("in_reply_to_status_id_str"),
            "conversation_id": (
                str(legacy.get("conversation_id_str") or legacy.get("conversation_id"))
                if legacy.get("conversation_id_str") or legacy.get("conversation_id")
                else None
            ),
            "is_retweet": bool(
                legacy.get("retweeted_status_id_str")
                or legacy.get("retweeted_status_result")
                or node.get("retweeted_status_result")
            ),
            "is_quote_tweet": bool(
                legacy.get("is_quote_status")
                or legacy.get("quoted_status_id_str")
                or legacy.get("quoted_status_result")
            ),
            "author_profile": (
                self._gql_users.get(author_handle.casefold(), {})
                if author_handle
                else {}
            ),
            "engagement": engagement,
            "images": list(dict.fromkeys(images)),
            "videos": list(dict.fromkeys(videos)),
            "gifs": list(dict.fromkeys(gifs)),
            "media": media_items,
            "media_alt_texts": list(dict.fromkeys(media_alt_texts)),
            "product_urls": list(dict.fromkeys(product_urls)),
        }
        existing = self._gql_tweets.get(tweet_id) or {}
        merged = dict(existing)
        for key, value in tweet_data.items():
            if key == "engagement":
                merged[key] = {**(existing.get(key) or {}), **value}
            elif key == "media":
                items = [*(existing.get(key) or []), *value]
                unique_items: list[dict[str, Any]] = []
                seen_items: set[tuple[str, str]] = set()
                for item in items:
                    item_key = (str(item.get("media_type")), str(item.get("url")))
                    if item_key not in seen_items:
                        seen_items.add(item_key)
                        unique_items.append(item)
                merged[key] = unique_items
            elif key in {"images", "videos", "gifs", "media", "media_alt_texts", "product_urls"}:
                merged[key] = list(dict.fromkeys([*(existing.get(key) or []), *value]))
            elif value is not None and value != "" and value != {}:
                merged[key] = value
        self._gql_tweets[tweet_id] = merged

    async def run(self) -> list[dict]:
        async with async_playwright() as pw:
            args = ["--disable-blink-features=AutomationControlled"]
            Path(self.cfg.profile_dir).mkdir(parents=True, exist_ok=True)

            async def _on_context(c):
                await c.add_init_script(_STEALTH)

            # Routed the same way Instagram already is: bounded retry +
            # backoff per route and (for a platform in us_proxy_platforms)
            # US-IP validation, instead of one launch attempt + one CDP
            # fallback with no retry if the launch itself fails.
            context, _browser, route = await net_routing.open_routed_context(
                pw, "twitter", headless=self.cfg.headless, channel=self.cfg.browser_channel,
                profile_dir=self.cfg.profile_dir, user_agent=random_user_agent(),
                launch_args=args, viewport={"width": 1440, "height": 900}, on_context=_on_context,
            )
            _log.info("event=browser_launched platform=twitter route=%s", route.value)
            started = time.monotonic()
            try:
                page = context.pages[0] if context.pages else await context.new_page()
                page.set_default_navigation_timeout(self.cfg.nav_timeout_ms)
                self._attach_graphql_listener(page)
                authenticated = await ensure_authenticated(
                    context,
                    page,
                    base_url=self.cfg.base_url,
                    username=settings.twitter_username,
                    password=settings.twitter_password,
                    email=settings.twitter_email,
                    auth_token=settings.twitter_auth_token,
                    ct0=settings.twitter_ct0,
                    headless=self.cfg.headless,
                    captcha_wait_seconds=self.cfg.captcha_wait_seconds,
                    should_stop=self._cancel_check(),
                    job_id=self.cfg.job_id,
                )
                if not authenticated:
                    raise ScrapingError(
                        "Twitter/X requires an authenticated browser session. Run "
                        "`python -m app.platforms.twitter.auth` once with a visible browser."
                    )

                self._mark_phase("login", started)
                posts: list[dict] = []
                seen_ids: set[str] = set()

                if self.cfg.max_pages > 0 or not self.cfg.target_accounts:
                    search_url = self._search_url()
                    await self._goto_with_retry(page, search_url)
                    await page.wait_for_timeout(300)
                    await self._flush_graphql_responses()
                    articles = await _first_visible_locator(
                        page,
                        ("article[data-testid='tweet']", "article"),
                        self.cfg.nav_timeout_ms,
                    )
                    if articles is None:
                        self.warnings.append("X returned no visible posts for this search.")
                    else:
                        await self._flush_graphql_responses()
                        page_limit = self.cfg.max_pages if self.cfg.max_pages > 0 else 50
                        stalled_scrolls = 0
                        for page_number in range(page_limit):
                            before_seen = len(seen_ids)
                            entries = await self._snapshot_entries(page)
                            if entries is not None:
                                # X's new web UI: read every rendered post at once.
                                # "Discover more" only separates replies from
                                # suggestions on a post page; search results
                                # have no such section, so it is ignored here.
                                candidates = []
                                for entry in entries:
                                    if entry.get("ad"):
                                        continue
                                    if entry["post_id"] in seen_ids:
                                        continue
                                    try:
                                        candidates.append(self._post_from_entry(entry))
                                    except Exception as exc:
                                        _log.error(
                                            "event=twitter_post_extract_failed tweet_id=%s error=%s",
                                            entry.get("post_id"),
                                            exc,
                                        )
                            else:
                                candidates = None
                            if candidates is None:
                                candidates = []
                                count = await articles.count()
                                for index in range(count):
                                    article = articles.nth(index)
                                    try:
                                        candidate = await self._extract_post(article)
                                    except Exception as exc:
                                        tweet_id = await self._loggable_tweet_id(article)
                                        _log.error(
                                            "event=twitter_post_extract_failed tweet_id=%s error=%s",
                                            tweet_id,
                                            exc,
                                        )
                                        continue
                                    if candidate:
                                        candidates.append(candidate)
                            for post in candidates:
                                if post["post_id"] in seen_ids:
                                    continue
                                seen_ids.add(post["post_id"])
                                self.search_stats["posts_seen"] += 1
                                if not self._is_searchable_original(post):
                                    self._count_non_original(post)
                                    continue
                                if not self._matches_filters(post):
                                    continue
                                posts.append(post)
                                if self.cfg.max_products > 0 and len(posts) >= self.cfg.max_products:
                                    break

                            if self.cfg.max_products > 0 and len(posts) >= self.cfg.max_products:
                                break
                            if page_number + 1 >= page_limit:
                                break
                            stalled_scrolls = stalled_scrolls + 1 if len(seen_ids) == before_seen else 0
                            if stalled_scrolls >= 3:
                                break
                            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                            await asyncio.sleep(random.uniform(1.5, 2.5))
                            await self._flush_graphql_responses()

                if self.cfg.target_accounts and (self.cfg.max_products <= 0 or len(posts) < self.cfg.max_products):
                    for handle in self.cfg.target_accounts:
                        if self.cfg.max_products > 0 and len(posts) >= self.cfg.max_products:
                            break
                        account_url = f"{self.cfg.base_url.rstrip('/')}/{handle}"
                        try:
                            await self._goto_with_retry(page, account_url)
                            articles = await _first_visible_locator(
                                page,
                                ("article[data-testid='tweet']", "article"),
                                min(self.cfg.nav_timeout_ms, 10_000),
                            )
                            if articles is None:
                                continue
                            await self._flush_graphql_responses()
                            count = await articles.count()
                            for index in range(count):
                                article = articles.nth(index)
                                try:
                                    post = await self._extract_post(article)
                                except Exception as exc:
                                    tweet_id = await self._loggable_tweet_id(article)
                                    _log.error(
                                        "event=twitter_post_extract_failed tweet_id=%s handle=%s error=%s",
                                        tweet_id,
                                        handle,
                                        exc,
                                    )
                                    continue
                                if not post or post["post_id"] in seen_ids:
                                    continue
                                seen_ids.add(post["post_id"])
                                self.search_stats["posts_seen"] += 1
                                if not self._is_searchable_original(post):
                                    self._count_non_original(post)
                                    continue
                                if not self._matches_filters(post):
                                    continue
                                posts.append(post)
                                if self.cfg.max_products > 0 and len(posts) >= self.cfg.max_products:
                                    break
                        except TwitterSessionError:
                            raise
                        except (PlaywrightError, ScrapingError) as exc:
                            self.warnings.append(f"Could not read account timeline for @{handle}: {exc}")
                            _log.error(
                                "event=twitter_account_timeline_failed tweet_id=unknown handle=%s error=%s",
                                handle,
                                exc,
                            )

                self._mark_phase("search", started)
                if posts and (
                    self.cfg.include_comments
                    or self.cfg.scrape_account_details
                    or self.cfg.collect_author_followers
                    or self.cfg.detect_influencer
                ):
                    await self._enrich_posts(context, posts)
                self._mark_phase("enrichment", started)
                posts[:] = [post for post in posts if not post.get("_unavailable")]
                if not posts and self.search_stats["posts_seen"]:
                    stats = self.search_stats
                    self.warnings.append(
                        f"X showed {stats['posts_seen']} posts but none was kept: "
                        f"{stats['replies']} replies, {stats['reposts']} reposts, "
                        f"{stats['quotes']} quote posts, {stats['promoted']} promoted, "
                        f"{self.relevance_stats['rejected']} failed the relevance/date/"
                        "keyword filters (see tweet_relevance.rejection_samples)."
                    )
                return posts
            finally:
                await self._cancel_graphql_tasks()
                self.graphql_stats["tweets_evicted"] = getattr(self._gql_tweets, "evicted", 0)
                self.graphql_stats["users_evicted"] = getattr(self._gql_users, "evicted", 0)
                await context.close()
                if _browser is not None:
                    await _browser.close()

    async def _enrich_posts(self, context: BrowserContext, posts: list[dict]) -> None:
        page = await context.new_page()
        page.set_default_navigation_timeout(self.cfg.nav_timeout_ms)
        # Reading a reply's DOM (time, user name, text) should be instant. X
        # virtualises the thread, so an article scrolled away disappears; with
        # Playwright's 30s default each such reply stalled the job for 30s.
        if hasattr(page, "set_default_timeout"):
            page.set_default_timeout(5_000)
        self._attach_graphql_listener(page)
        profile_cache: dict[str, dict | None] = {}
        try:
            for post in posts:
                handle = post.get("author_handle")
                if handle:
                    cache_key = handle.casefold()
                    if cache_key not in profile_cache:
                        try:
                            profile_cache[cache_key] = await self._extract_profile(page, handle)
                        except TwitterSessionError:
                            raise
                        except Exception as exc:
                            profile_cache[cache_key] = None
                            _log.error(
                                "event=twitter_profile_extract_failed tweet_id=%s username=%s error=%s",
                                post.get("post_id", "unknown"),
                                handle,
                                exc,
                            )
                    profile = profile_cache[cache_key]
                    if profile:
                        profile_data = {
                            **(post.get("author_profile") or {}),
                            **{key: value for key, value in profile.items() if value is not None},
                        }
                        followers = profile_data.get("follower_count")
                        if followers is None:
                            followers = post.get("author_followers")
                        post["author_user_id"] = (
                            profile_data.get("user_id") or post.get("author_user_id")
                        )
                        post["author_followers"] = (
                            followers if self.cfg.collect_author_followers else None
                        )
                        if self.cfg.scrape_account_details:
                            post["author_following_count"] = (
                                profile_data.get("following_count")
                                if profile_data.get("following_count") is not None
                                else post.get("author_following_count")
                            )
                            post["author_posts_count"] = (
                                profile_data.get("posts_count")
                                if profile_data.get("posts_count") is not None
                                else post.get("author_posts_count")
                            )
                            post["author_profile"] = profile_data
                        post["_follower_count_for_classification"] = followers
                        post["_profile_for_classification"] = profile_data
                    elif post.get("author_followers") is not None:
                        post["_follower_count_for_classification"] = post[
                            "author_followers"
                        ]
                        if not self.cfg.collect_author_followers:
                            post["author_followers"] = None

                if self.cfg.include_comments:
                    try:
                        comments = await self._extract_comments(page, post)
                    except TwitterSessionError:
                        raise
                    except Exception as exc:
                        comments = []
                        self.warnings.append(
                            f"Could not collect replies for X post {post.get('post_id', 'unknown')}: {exc}"
                        )
                        _log.error(
                            "event=twitter_reply_collection_failed tweet_id=%s error=%s",
                            post.get("post_id", "unknown"),
                            exc,
                        )
                    for comment in (
                        comments if self.cfg.collect_commenter_profiles else []
                    ):
                        commenter = comment.get("commenter_username")
                        if not commenter:
                            continue
                        commenter_key = commenter.casefold()
                        if commenter_key not in profile_cache:
                            try:
                                profile_cache[commenter_key] = await self._commenter_profile(
                                    page, commenter
                                )
                            except TwitterSessionError:
                                raise
                            except Exception as exc:
                                profile_cache[commenter_key] = None
                                _log.error(
                                    "event=twitter_commenter_profile_failed tweet_id=%s username=%s error=%s",
                                    post.get("post_id", "unknown"),
                                    commenter,
                                    exc,
                                )
                        commenter_profile = profile_cache[commenter_key]
                        if commenter_profile and not comment.get("author_location"):
                            comment["author_location"] = commenter_profile.get("location")
                        comment.pop("commenter_username", None)
                    post["comments"] = comments

            post_counts = account_post_counts(posts)
            review_counts: dict[str, int] = {}
            engagement_totals: dict[str, list[int]] = {}
            for post in posts:
                handle = (post.get("author_handle") or "").casefold()
                if not handle:
                    continue
                if post.get("is_customer_review"):
                    review_counts[handle] = review_counts.get(handle, 0) + 1
                metrics = post.get("engagement") or {}
                available_metrics = [
                    metrics.get(key)
                    for key in ("likes", "comments", "reposts", "quotes")
                    if metrics.get(key) is not None
                ]
                if available_metrics:
                    interactions = sum(int(value) for value in available_metrics)
                    engagement_totals.setdefault(handle, []).append(interactions)

            for post in posts:
                handle = (post.get("author_handle") or "").casefold()
                profile = (
                    post.get("_profile_for_classification")
                    or post.get("author_profile")
                    or {}
                )
                followers = post.get("_follower_count_for_classification")
                classification = (
                    classify_account(
                        display_name=post.get("author_name"),
                        username=post.get("author_handle"),
                        bio=profile.get("bio"),
                        verified=profile.get("is_verified"),
                        follower_count=followers,
                        relevant_post_count=post_counts.get(handle, 0),
                        customer_review_count=review_counts.get(handle, 0),
                        influencer_min_followers=self.cfg.influencer_min_followers,
                        brand=self.cfg.search_brand,
                    )
                    if self.cfg.detect_influencer
                    else {"account_type": "Other", "is_influencer": False}
                )
                post["account_classification"] = classification["account_type"]
                profile_terms = set(
                    re.findall(r"[a-z0-9]+", (profile.get("bio") or "").casefold())
                )
                evidence = []
                if profile_terms & {
                    "tech", "technology", "electronics", "gadget", "reviewer"
                }:
                    evidence.append("technology_or_review_profile")
                if post_counts.get(handle, 0) >= 2:
                    evidence.append("multiple_relevant_posts")
                if review_counts.get(handle, 0):
                    evidence.append("product_review_experience")
                post["influencer_details"] = {
                    "is_influencer": classification["is_influencer"],
                    "account_type": classification["account_type"],
                    "followers_threshold": self.cfg.influencer_min_followers,
                    "relevant_product_tweet_count": post_counts.get(handle, 0),
                    "average_engagement_on_relevant_tweets": (
                        round(sum(engagement_totals.get(handle, []))
                              / len(engagement_totals[handle]), 2)
                        if engagement_totals.get(handle)
                        else None
                    ),
                    "classification_evidence": evidence,
                }
                if self.cfg.calculate_engagement_rate:
                    post["engagement_rate"] = engagement_rate(
                        post.get("engagement") or {}, followers
                    )
                post.pop("_profile_for_classification", None)
                post.pop("_follower_count_for_classification", None)
        finally:
            await page.close()

    _MAX_COMMENTER_PROFILE_VISITS = 20

    async def _commenter_profile(self, page: Page, handle: str) -> dict | None:
        """A commenter's profile, from the GraphQL data X already served.

        Reply payloads carry each replier's user object (location included),
        so no page visit is needed for most commenters. Opening one profile
        page per commenter (up to 200 per post) cost ~10s each and dominated
        the job time; only a few uncached commenters per job are opened.
        """
        cached = self._gql_users.get(handle.casefold())
        if cached:
            self.commenter_profile_stats["from_reply_data"] += 1
            return {
                **cached,
                "is_verified": cached.get("is_verified") if self.cfg.collect_verified_status else None,
            }
        if self._commenter_profile_visits >= self._MAX_COMMENTER_PROFILE_VISITS:
            if not self.commenter_profile_stats["skipped_over_cap"]:
                self.warnings.append(
                    f"Commenter profile pages are capped at {self._MAX_COMMENTER_PROFILE_VISITS} "
                    "per job; commenters whose profile was not in X's reply data after that "
                    "have no author_location (count: execution_meta.actual.commenter_profiles)."
                )
            self.commenter_profile_stats["skipped_over_cap"] += 1
            return None
        self._commenter_profile_visits += 1
        self.commenter_profile_stats["pages_opened"] += 1
        return await self._extract_profile(page, handle)

    async def _extract_profile(self, page: Page, handle: str) -> dict | None:
        profile_url = f"{self.cfg.base_url.rstrip('/')}/{handle}"
        def complete(user: dict | None) -> bool:
            # An empty bio is dropped from the cache, so it is not required.
            return bool(
                user
                and user.get("follower_count") is not None
                and user.get("following_count") is not None
            )

        cached = self._gql_users.get(handle.casefold())
        if complete(cached):
            return {
                **cached,
                "is_verified": cached.get("is_verified") if self.cfg.collect_verified_status else None,
            }
        user_name = None
        try:
            await asyncio.sleep(self._pacing_delay())
            await self._goto_with_retry(page, profile_url)
            # The profile page's UserByScreenName payload carries everything;
            # return as soon as it arrives instead of waiting on the DOM (X's
            # new UI has no data-testid="UserName", so that wait always ran
            # to its full timeout).
            for _ in range(20):
                await page.wait_for_timeout(250)
                await self._flush_graphql_responses()
                if complete(self._gql_users.get(handle.casefold())):
                    break
            else:
                user_name = await _first_visible_locator(
                    page, ('[data-testid="UserName"]',), 2_000
                )
                await self._flush_graphql_responses()
        except PlaywrightTimeoutError:
            user_name = None
        cached = self._gql_users.get(handle.casefold()) or cached
        if user_name is None:
            if cached:
                return {
                    **cached,
                    "is_verified": cached.get("is_verified") if self.cfg.collect_verified_status else None,
                }
            self.warnings.append(f"Could not read the X profile for @{handle}.")
            return None

        async def text_for(selector: str) -> str | None:
            locator = page.locator(selector).first
            if not await locator.count():
                return None
            try:
                value = (await locator.inner_text(timeout=2_000)).strip()
            except PlaywrightTimeoutError:
                return None
            return value or None

        links = await page.locator("a[href]").evaluate_all(
            """nodes => nodes.map(node => ({
                path: new URL(node.href).pathname.replace(/\\/$/, ''),
                text: node.innerText || '',
                label: node.getAttribute('aria-label') || ''
            }))"""
        )
        counts = _profile_counts_from_links(links, handle)

        verified = await user_name.locator('[data-testid="icon-verified"]').count() > 0
        user_id = await user_name.get_attribute("data-user-id")
        website_locator = page.locator('[data-testid="UserUrl"] a').first
        website = (
            await website_locator.get_attribute("href")
            if await website_locator.count()
            else None
        )
        profile_image = page.locator('img[src*="profile_images"]').first
        profile_image_url = (
            await profile_image.get_attribute("src")
            if await profile_image.count()
            else None
        )
        dom_profile = {
            "profile_url": profile_url,
            "bio": await text_for('[data-testid="UserDescription"]'),
            **counts,
            "user_id": user_id,
            "location": await text_for('[data-testid="UserLocation"]'),
            "website": website,
            "joined_at": await text_for('[data-testid="UserJoinDate"]'),
            "is_verified": verified if self.cfg.collect_verified_status else None,
            "profile_image_url": profile_image_url,
        }
        if cached:
            for k, v in cached.items():
                if dom_profile.get(k) is None and v is not None:
                    dom_profile[k] = v
            # The profile page abbreviates counts ("171K Followers"); GraphQL
            # carries the exact integers, so those always win.
            for k in ("follower_count", "following_count", "posts_count", "location"):
                if cached.get(k) is not None:
                    dom_profile[k] = cached[k]
            if not self.cfg.collect_verified_status:
                dom_profile["is_verified"] = None
        return dom_profile

    async def _load_more_replies(self, page: Page, tweet_id: str) -> bool:
        if not hasattr(page, "get_by_role"):
            return False
        buttons = page.get_by_role(
            "button",
            name=re.compile(
                r"show more replies|show additional replies|show probable spam|show replies",
                re.I,
            ),
        )
        if not await buttons.count():
            return False
        button = buttons.first
        if not await button.is_visible():
            return False
        try:
            await button.click(timeout=2_000)
        except PlaywrightTimeoutError:
            # X often keeps the button but ignores the click (no more replies
            # to serve, or still loading); scrolling continues regardless.
            _log.info("event=twitter_show_more_replies_no_response tweet_id=%s", tweet_id)
            return False
        await asyncio.sleep(random.uniform(1, 2))
        await self._flush_graphql_responses()
        return True

    async def _extract_comments(self, page: Page, post: dict) -> list[dict]:
        post_id = str(post["post_id"])
        try:
            await asyncio.sleep(self._pacing_delay())
            await self._goto_with_retry(page, post["url"], post_id)
            await page.wait_for_timeout(300)
            await self._flush_graphql_responses()
        except TwitterSessionError:
            raise
        except (PlaywrightTimeoutError, ScrapingError) as exc:
            self.warnings.append(f"Could not open replies for X post {post_id}: {exc}")
            if isinstance(exc, ScrapingError) and "unavailable" in str(exc).casefold():
                post["_unavailable"] = True
            _log.error(
                "event=twitter_replies_open_failed tweet_id=%s error=%s",
                post_id,
                exc,
            )
            return []

        articles = await _first_visible_locator(
            page,
            ("article[data-testid='tweet']", "article"),
            min(self.cfg.nav_timeout_ms, 10_000),
        )
        if articles is None:
            # Slow render or a transient wall: keep the post (its search-page
            # data is valid) and report that replies could not be read.
            self.warnings.append(f"Replies for X post {post_id} did not render.")
            _log.warning(
                "event=twitter_tweet_unavailable tweet_id=%s reason=no_visible_tweet",
                post_id,
            )
            return []
        await self._flush_graphql_responses()
        await self._refresh_focal_post(articles, post)

        comments: list[dict] = []
        root_conversation_id = str(post.get("conversation_id") or post_id)
        seen_ids = {post_id}
        seen_dom_ids = {post_id}
        seen_graphql_ids: set[str] = set()

        def append_reply(item: dict[str, Any]) -> bool:
            reply_id = str(item.get("post_id") or "")
            if not reply_id or reply_id == post_id:
                return False
            if reply_id in seen_ids:
                self.reply_collection_stats["duplicates"] += 1
                return False
            if item.get("is_promoted") or item.get("promoted"):
                # An ad X shows under the post, not a reply to it.
                self.reply_collection_stats["promoted_skipped"] = (
                    self.reply_collection_stats.get("promoted_skipped", 0) + 1
                )
                return False
            if reply_id.isdigit() and post_id.isdigit() and int(reply_id) < int(post_id):
                # X ids grow with time, so a reply can never be older than
                # its post: this is an unlabelled ad or a suggestion.
                self.reply_collection_stats["older_than_post"] = (
                    self.reply_collection_stats.get("older_than_post", 0) + 1
                )
                return False
            conversation_id = item.get("conversation_id")
            if not self._belongs_to_conversation(item, root_conversation_id):
                if conversation_id is None:
                    self.reply_collection_stats["conversation_id_missing"] += 1
                else:
                    self.reply_collection_stats["conversation_mismatch"] += 1
                if len(self.reply_collection_stats["mismatch_samples"]) < 10:
                    self.reply_collection_stats["mismatch_samples"].append(
                        {
                            "tweet_id": post_id,
                            "reply_id": reply_id,
                            "conversation_id": conversation_id,
                            "parent_tweet_id": (
                                item.get("parent_tweet_id")
                                or item.get("in_reply_to_status_id")
                            ),
                        }
                    )
                return False

            parent_id = (
                item.get("parent_tweet_id")
                or item.get("in_reply_to_status_id")
            )
            author_handle = item.get("author_handle")
            gql_reply = self._gql_tweets.get(reply_id) or {}
            dom_engagement = item.get("engagement") or {}
            gql_engagement = gql_reply.get("engagement") or {}
            engagement = {
                key: _first_not_none(dom_engagement.get(key), gql_engagement.get(key))
                for key in ("likes", "comments", "reposts", "views")
            }
            author_profile = (
                self._gql_users.get((author_handle or "").casefold())
                or item.get("author_profile")
                or {}
            )
            comments.append(
                {
                    "review_id": reply_id,
                    "review_text": str(gql_reply.get("text") or item.get("text") or ""),
                    "author_handle": author_handle,
                    "author_name": item.get("author_name"),
                    "author_user_id": (
                        item.get("author_user_id") or author_profile.get("user_id")
                    ),
                    "author_location": author_profile.get("location"),
                    "posted_at": item.get("published_at"),
                    "like_count": engagement.get("likes"),
                    "comment_count": engagement.get("comments"),
                    "repost_count": engagement.get("reposts"),
                    "view_count": engagement.get("views"),
                    "parent_id": str(parent_id) if parent_id else None,
                    "images": list(item.get("images") or gql_reply.get("images") or []),
                    "videos": list(item.get("videos") or gql_reply.get("videos") or []),
                    "commenter_username": author_handle,
                }
            )
            seen_ids.add(reply_id)
            self.reply_collection_stats["collected"] += 1
            return True

        if await self._snapshot_entries(page) is not None:
            await self._extract_comments_new_ui(
                page, post, post_id, root_conversation_id, append_reply, comments
            )
            # Replies X loaded (TweetDetail) but never rendered on the page.
            self._merge_graphql_replies(
                post_id, root_conversation_id, set(), append_reply, comments
            )
            await self._expand_sub_threads(
                page, post_id, root_conversation_id, append_reply, comments
            )
            return comments

        stalled_scrolls = 0
        more_clicks = 0
        while True:
            more_loaded = await self._load_more_replies(page, post_id)
            more_clicks += int(more_loaded)
            newly_seen = 0
            for article in await articles.all():
                try:
                    item = await self._extract_post(article)
                except Exception as exc:
                    reply_id = await self._loggable_tweet_id(article)
                    _log.error(
                        "event=twitter_reply_extract_failed tweet_id=%s reply_id=%s error=%s",
                        post_id,
                        reply_id,
                        exc,
                    )
                    continue
                if not item:
                    continue
                reply_id = str(item["post_id"])
                if reply_id == post_id:
                    continue
                if reply_id in seen_dom_ids:
                    self.reply_collection_stats["duplicates"] += 1
                    continue
                seen_dom_ids.add(reply_id)
                newly_seen += int(append_reply(item))
                if (
                    self.cfg.max_comments_per_post > 0
                    and len(comments) >= self.cfg.max_comments_per_post
                ):
                    return comments

            added, full = self._merge_graphql_replies(
                post_id, root_conversation_id, seen_graphql_ids, append_reply, comments
            )
            newly_seen += added
            if full:
                return comments

            stalled_scrolls = stalled_scrolls + 1 if not newly_seen and not more_loaded else 0
            if more_clicks >= 100:
                _log.warning(
                    "event=twitter_show_more_replies_limit tweet_id=%s clicks=%d",
                    post_id,
                    more_clicks,
                )
                break
            if stalled_scrolls >= 2:
                break
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(random.uniform(1.5, 2.5))
            await self._flush_graphql_responses()
        return comments

    async def _extract_comments_new_ui(
        self,
        page: Page,
        post: dict,
        post_id: str,
        root_conversation_id: str,
        append_reply,
        comments: list[dict],
    ) -> list[dict]:
        """Replies from X's new web UI post page.

        Replies are listed after the post and before the "Discover more"
        suggestions. X groups a comment with its reply chain; within a group
        each entry replies to the one above it, and the group's last entry
        carries a bottom divider. The first entry of a group replies to the
        post itself.
        """
        parent_of: dict[str, str] = {}
        seen: set[str] = set()
        focal_done = False
        stalled = 0
        more_clicks = 0
        limit = self.cfg.max_comments_per_post
        while True:
            more_loaded = await self._load_more_replies(page, post_id)
            more_clicks += int(more_loaded)
            await self._flush_graphql_responses()
            entries = await self._snapshot_entries(page) or []
            newly_seen = 0
            prev: dict[str, Any] | None = None
            for entry in entries:
                if entry.get("ad") or entry.get("promoted"):
                    continue
                if entry.get("after_discover"):
                    break
                entry_id = str(entry["post_id"])
                if entry_id == post_id:
                    if not focal_done:
                        self._refresh_focal_from_entry(entry, post)
                        focal_done = True
                    prev = entry
                    continue
                if entry_id not in parent_of:
                    if prev is None:
                        # first visible entry after scrolling: its thread
                        # predecessor may be off-screen; default to the post
                        parent_of[entry_id] = post_id
                    elif str(prev["post_id"]) == post_id or prev.get("thread_end"):
                        parent_of[entry_id] = post_id
                    else:
                        parent_of[entry_id] = str(prev["post_id"])
                prev = entry
                if entry_id in seen:
                    continue
                seen.add(entry_id)
                item = self._post_from_entry(entry, in_conversation_of=root_conversation_id)
                gql_parent = item.get("parent_tweet_id")
                item["parent_tweet_id"] = gql_parent or parent_of[entry_id]
                newly_seen += int(append_reply(item))
                if limit > 0 and len(comments) >= limit:
                    return comments
            stalled = stalled + 1 if not newly_seen and not more_loaded else 0
            if more_clicks >= 100 or stalled >= 3:
                break
            # Scroll a bit less than a screen so consecutive snapshots overlap
            # and each reply's thread predecessor is seen with it.
            await page.evaluate("window.scrollBy(0, Math.round(window.innerHeight * 0.8))")
            await asyncio.sleep(random.uniform(1, 2))
        return comments

    def _limit_reached(self, comments: list[dict]) -> bool:
        limit = self.cfg.max_comments_per_post
        return limit > 0 and len(comments) >= limit

    def _merge_graphql_replies(
        self,
        post_id: str,
        root_conversation_id: str,
        seen_graphql_ids: set[str],
        append_reply,
        comments: list[dict],
    ) -> tuple[int, bool]:
        """Add replies of this conversation that X sent in its GraphQL
        responses but the page did not render (or rendered off-screen).
        Returns (how many were added, whether the reply limit is reached)."""
        added = 0
        for reply_id, gql_item in list(self._gql_tweets.items()):
            if reply_id in seen_graphql_ids or reply_id == post_id:
                continue
            seen_graphql_ids.add(reply_id)
            conversation_id = gql_item.get("conversation_id")
            if conversation_id is not None and str(conversation_id) != root_conversation_id:
                continue
            parent_id = gql_item.get("in_reply_to_status_id")
            if not parent_id and str(conversation_id or "") != root_conversation_id:
                continue
            item = {**gql_item, "post_id": reply_id, "parent_tweet_id": parent_id}
            added += int(append_reply(item))
            if self._limit_reached(comments):
                return added, True
        return added, False

    async def _expand_sub_threads(
        self,
        page: Page,
        post_id: str,
        root_conversation_id: str,
        append_reply,
        comments: list[dict],
    ) -> None:
        """Collect replies to replies.

        X's reply count includes replies to replies, but the post page only
        shows the start of each sub-thread; the rest is on the reply's own
        page. Every collected reply whose own reply count is higher than the
        replies collected under it is opened (most missing first), up to
        _MAX_SUB_THREAD_VISITS pages per post.
        """
        visited: set[str] = set()
        while not self._limit_reached(comments) and len(visited) < _MAX_SUB_THREAD_VISITS:
            children: dict[str, int] = {}
            for comment in comments:
                parent = str(comment.get("parent_id") or "")
                children[parent] = children.get(parent, 0) + 1
            pending = sorted(
                (
                    ((comment.get("comment_count") or 0) - children.get(comment["review_id"], 0),
                     comment["review_id"])
                    for comment in comments
                    if comment["review_id"] not in visited
                ),
                reverse=True,
            )
            if not pending or pending[0][0] <= 0:
                return
            reply_id = pending[0][1]
            visited.add(reply_id)
            self.reply_collection_stats["sub_thread_visits"] = (
                self.reply_collection_stats.get("sub_thread_visits", 0) + 1
            )
            await self._collect_sub_thread(
                page, reply_id, root_conversation_id, append_reply, comments
            )

    async def _collect_sub_thread(
        self,
        page: Page,
        reply_id: str,
        root_conversation_id: str,
        append_reply,
        comments: list[dict],
    ) -> None:
        """Replies shown on one reply's own page (below that reply)."""
        url = f"{self.cfg.base_url.rstrip('/')}/i/status/{reply_id}"
        try:
            await asyncio.sleep(self._pacing_delay())
            await self._goto_with_retry(page, url, reply_id)
            await page.wait_for_timeout(300)
            await self._flush_graphql_responses()
        except TwitterSessionError:
            raise
        except (PlaywrightTimeoutError, ScrapingError) as exc:
            _log.info("event=twitter_sub_thread_open_failed reply_id=%s error=%s", reply_id, exc)
            return
        if await _first_visible_locator(
            page, ("article[data-testid='tweet']", "article"), min(self.cfg.nav_timeout_ms, 10_000)
        ) is None:
            return

        ancestors: set[str] = set()  # the post and the chain above this reply
        focal_seen = False
        parent_of: dict[str, str] = {}
        stalled = 0
        more_clicks = 0
        while True:
            more_loaded = await self._load_more_replies(page, reply_id)
            more_clicks += int(more_loaded)
            await self._flush_graphql_responses()
            entries = await self._snapshot_entries(page) or []
            newly_seen = 0
            prev: dict[str, Any] | None = None
            for entry in entries:
                if entry.get("ad") or entry.get("promoted"):
                    continue
                if entry.get("after_discover"):
                    break
                entry_id = str(entry["post_id"])
                if entry_id == reply_id:
                    focal_seen = True
                    prev = entry
                    continue
                if not focal_seen:
                    ancestors.add(entry_id)
                    continue
                if entry_id in ancestors:
                    continue
                if entry_id not in parent_of:
                    if prev is None or str(prev["post_id"]) == reply_id or prev.get("thread_end"):
                        parent_of[entry_id] = reply_id
                    else:
                        parent_of[entry_id] = str(prev["post_id"])
                prev = entry
                item = self._post_from_entry(entry, in_conversation_of=root_conversation_id)
                item["parent_tweet_id"] = item.get("parent_tweet_id") or parent_of[entry_id]
                newly_seen += int(append_reply(item))
                if self._limit_reached(comments):
                    return
            stalled = stalled + 1 if not newly_seen and not more_loaded else 0
            if more_clicks >= 20 or stalled >= 2:
                break
            await page.evaluate("window.scrollBy(0, Math.round(window.innerHeight * 0.8))")
            await asyncio.sleep(random.uniform(1, 2))
        self._merge_graphql_replies(reply_id, root_conversation_id, set(), append_reply, comments)

    async def _refresh_focal_post(self, articles: Locator, post: dict) -> None:
        """Re-read the post's own counts on its detail page.

        The search page can be minutes older than the detail visit, and the
        detail page's TweetDetail payload carries the authoritative counts
        (including views), so the post's engagement is updated from there.
        """
        post_id = str(post["post_id"])
        gql = self._gql_tweets.get(post_id) or {}
        if gql.get("comments_disabled") is not None:
            post["comments_disabled"] = gql["comments_disabled"]
        if not getattr(self.cfg, "include_engagement", False):
            return
        dom_metrics: dict[str, int] = {}
        dom_complete = False
        try:
            for article in (await articles.all())[:5]:
                article_id, _ = await self._article_status(article)
                if article_id == post_id:
                    dom_metrics, dom_complete = await self._engagement(article)
                    break
        except (PlaywrightError, AttributeError, TypeError) as exc:
            _log.warning(
                "event=twitter_focal_metrics_failed tweet_id=%s error=%s", post_id, exc
            )
        fresh = _merge_engagement_counts(
            dom_metrics, gql.get("engagement") or {}, dom_is_complete=dom_complete
        )
        if fresh:
            post["engagement"] = {**(post.get("engagement") or {}), **fresh}

    def _belongs_to_conversation(self, item: dict[str, Any], root_id: str) -> bool:
        conversation_id = item.get("conversation_id")
        if conversation_id is not None:
            return str(conversation_id) == root_id

        parent_id = str(item.get("parent_tweet_id") or "")
        visited: set[str] = set()
        # Same explicit depth cap as mapper.thread_root (range(50)), on top
        # of the cycle guard.
        while parent_id and parent_id not in visited and len(visited) < _MAX_PARENT_WALK:
            if parent_id == root_id:
                return True
            visited.add(parent_id)
            parent = self._gql_tweets.get(parent_id)
            if not parent:
                return False
            parent_conversation_id = parent.get("conversation_id")
            if (
                parent_conversation_id is not None
                and str(parent_conversation_id) != root_id
            ):
                return False
            parent_id = str(parent.get("in_reply_to_status_id") or "")
        return False

    def _search_url(self) -> str:
        tab_filter = {"top": "top", "latest": "live", "media": "media"}.get(
            self.cfg.search_tab
        )
        params = {"q": self.cfg.search_text, "src": "typed_query"}
        if tab_filter:
            params["f"] = tab_filter
        return f"{self.cfg.base_url.rstrip('/')}/search?{urlencode(params)}"

    def _is_searchable_original(self, post: dict[str, Any]) -> bool:
        if not post.get("is_original") or post.get("is_promoted") or post.get("is_retweet"):
            return False
        if str(post.get("conversation_id") or "") != str(post.get("post_id") or ""):
            return False
        if post.get("is_quote_tweet") and not getattr(self.cfg, "include_quote_tweets", False):
            return False
        return True

    def _matches_filters(self, post: dict) -> bool:
        if not self._is_searchable_original(post):
            return False
        text = post["text"]
        relevance_text = " ".join(
            [text, *[str(value) for value in post.get("media_alt_texts", [])]]
        )
        relevance = product_relevance(
            relevance_text,
            product=self.cfg.search_product,
            brand=self.cfg.search_brand,
            category=self.cfg.search_category,
            keywords=self.cfg.search_keywords,
            aliases=self.cfg.product_aliases,
            minimum_score=self.cfg.min_relevance_score,
        )
        post.update(
            relevance_score=relevance["score"],
            matched_product_keywords=relevance["matched_keywords"],
            matched_product_terms=relevance["matched_terms"],
            relevance_reason=relevance["reason"],
            is_relevant=relevance["is_relevant"],
        )
        review = review_category(text)
        extracted_brand = extract_brand(relevance_text, preferred_brand=self.cfg.search_brand)
        extracted_price = extract_price(relevance_text)
        extracted_specs = (
            extract_product_specs(relevance_text)
            if getattr(self.cfg, "include_product_specs", False)
            else {}
        )
        post.update(
            brand=extracted_brand,
            price=extracted_price,
            specifications=extracted_specs,
            review_category=review["category"] if self.cfg.include_reviews else None,
            is_customer_review=(
                review["is_customer_review"] if self.cfg.include_reviews else False
            ),
            sentiment=(
                review["sentiment"] if self.cfg.include_sentiment_analysis else None
            ),
        )

        self.relevance_stats["evaluated"] += 1
        rejection_reason = None
        lowered = text.casefold()
        excluded = next(
            (
                term for term in self.cfg.exclude_keywords
                if term and term.casefold() in lowered
            ),
            None,
        )
        if excluded:
            rejection_reason = f"excluded keyword: {excluded}"

        min_price = getattr(self.cfg, "min_price", None)
        max_price = getattr(self.cfg, "max_price", None)
        req_currency = getattr(self.cfg, "currency", None)
        require_price = getattr(self.cfg, "require_price", False)
        if not rejection_reason and (require_price or min_price is not None or max_price is not None):
            if extracted_price is None:
                if require_price:
                    rejection_reason = "missing required price"
            else:
                amount = extracted_price.get("amount")
                price_curr = (extracted_price.get("currency") or "").upper()
                if req_currency and price_curr and price_curr != req_currency.upper():
                    rejection_reason = f"currency mismatch ({price_curr} != {req_currency.upper()})"
                elif min_price is not None and amount is not None and amount < min_price:
                    rejection_reason = f"price below min_price ({amount} < {min_price})"
                elif max_price is not None and amount is not None and amount > max_price:
                    rejection_reason = f"price above max_price ({amount} > {max_price})"

        published_at = post.get("published_at")
        if not rejection_reason and published_at:
            try:
                post_date = datetime.fromisoformat(published_at.replace("Z", "+00:00")).date()
            except ValueError:
                post_date = None
            if post_date and not self.cfg.start_date <= post_date <= self.cfg.end_date:
                rejection_reason = "published date outside requested range"
        if not rejection_reason and not relevance.get("matched_terms"):
            rejection_reason = "no configured product keyword or synonym in the main post"
        elif not rejection_reason and not relevance["is_relevant"]:
            rejection_reason = relevance["reason"]

        if rejection_reason:
            self.relevance_stats["rejected"] += 1
            if len(self.relevance_stats["rejection_samples"]) < 25:
                self.relevance_stats["rejection_samples"].append(
                    {
                        "tweet_id": post["post_id"],
                        "relevance_score": relevance["score"],
                        "reason": rejection_reason,
                    }
                )
            post["is_relevant"] = False
            post["relevance_reason"] = rejection_reason
            return False

        self.relevance_stats["accepted"] += 1
        return True

    async def _snapshot_entries(self, page: Page) -> list[dict] | None:
        """Every post rendered by X's new web UI, in page order; None when the
        page uses the older (data-testid) markup."""
        if not hasattr(page, "evaluate"):
            return None
        try:
            entries = await page.evaluate(_NEW_UI_SNAPSHOT_JS)
        except Exception as exc:
            _log.warning("event=twitter_new_ui_snapshot_failed error=%s", exc)
            return None
        return entries if isinstance(entries, list) else None

    def _post_from_entry(self, entry: dict[str, Any], *, in_conversation_of: str | None = None) -> dict:
        """A post dict (same shape as ``_extract_post``) from a new-UI entry.

        GraphQL data for the post, when X served it, wins over the page. On a
        post page, replies get ``conversation_id`` = the conversation they are
        listed under (``in_conversation_of``).
        """
        post_id = str(entry["post_id"])
        handle = entry.get("handle")
        gql = self._gql_tweets.get(post_id) or {}
        gql_user = self._gql_users.get((handle or "").casefold(), {})

        metrics: dict[str, int] = {}
        if self.cfg.include_engagement:
            dom_metrics: dict[str, int] = {}
            complete = False
            label = entry.get("counts_label") or entry.get("action_label")
            if label:
                dom_metrics = _metrics_from_label(label)
                for key in ("comments", "reposts", "likes", "bookmarks"):
                    dom_metrics.setdefault(key, 0)
                complete = True
            metrics = _merge_engagement_counts(
                dom_metrics, gql.get("engagement") or {}, dom_is_complete=complete
            )

        images = list(gql.get("images") or []) if self.cfg.include_images else []
        if self.cfg.include_images:
            images.extend(entry.get("images") or [])
        videos = list(gql.get("videos") or []) if self.cfg.include_videos else []
        gifs = list(gql.get("gifs") or []) if self.cfg.include_videos else []
        if self.cfg.include_videos and not videos:
            videos.extend(entry.get("videos") or [])

        media_items = list(gql.get("media") or [])
        if self.cfg.include_images:
            media_items.extend({"media_type": "image", "url": u, "thumbnail_url": None} for u in images)
        if self.cfg.include_videos:
            media_items.extend({"media_type": "video", "url": u, "thumbnail_url": None} for u in videos)
            media_items.extend({"media_type": "gif", "url": u, "thumbnail_url": None} for u in gifs)
        unique_media: list[dict[str, Any]] = []
        seen_media: set[tuple[str, str]] = set()
        for item in media_items:
            key = (str(item.get("media_type")), str(item.get("url")))
            if key[1] and key not in seen_media:
                seen_media.add(key)
                unique_media.append(item)

        product_urls: list[str] = []
        if self.cfg.include_product_urls:
            product_urls = list(gql.get("product_urls") or [])
            for info in entry.get("links") or []:
                href = info.get("href") or ""
                parsed = urlparse(href)
                if parsed.scheme in {"http", "https"} and parsed.hostname not in _TWITTER_HOSTS:
                    product_urls.append(href)
                elif parsed.hostname == "t.co":
                    for candidate in (info.get("title"), info.get("text")):
                        norm = _normalize_external_url(candidate)
                        if norm:
                            product_urls.append(norm)
                            break

        parent_id = gql.get("in_reply_to_status_id")
        if gql.get("conversation_id") is not None:
            conversation_id = str(gql["conversation_id"])
        elif in_conversation_of is not None:
            conversation_id = str(in_conversation_of)
        elif entry.get("replying_to"):
            conversation_id = None  # a reply whose thread is unknown
        else:
            # Search results in the new UI carry no reply marker; a listed
            # result is treated as its own conversation start. The post page
            # visit re-checks this (see _refresh_focal_from_entry).
            conversation_id = post_id
        is_retweet = bool(gql.get("is_retweet")) or bool(entry.get("reposted"))
        is_original = (
            not parent_id
            and conversation_id == post_id
            and not is_retweet
            and not entry.get("replying_to")
        )
        return {
            "post_id": post_id,
            "url": f"{self.cfg.base_url.rstrip('/')}/{handle}/status/{post_id}",
            "text": gql.get("text") or entry.get("text") or "",
            "comments_disabled": gql.get("comments_disabled"),
            "media_alt_texts": list(dict.fromkeys([
                *(gql.get("media_alt_texts") or []), *(entry.get("alts") or [])])),
            "author_name": entry.get("name") or gql.get("author_name"),
            "author_handle": handle or gql.get("author_handle"),
            "author_user_id": gql.get("author_user_id") or gql_user.get("user_id"),
            "author_url": f"{self.cfg.base_url.rstrip('/')}/{handle}" if handle else None,
            "author_verified": entry.get("verified"),
            "author_followers": _first_not_none(
                gql.get("author_followers"), gql_user.get("follower_count")),
            "author_following_count": _first_not_none(
                gql_user.get("following_count"), gql.get("author_following_count")),
            "author_posts_count": _first_not_none(
                gql_user.get("posts_count"), gql.get("author_posts_count")),
            "author_profile": dict(gql_user) or None,
            "published_at": gql.get("published_at") or _snowflake_time(post_id),
            "engagement": metrics,
            "images": list(dict.fromkeys(images)),
            "videos": list(dict.fromkeys(videos)),
            "gifs": list(dict.fromkeys(gifs)),
            "media": unique_media,
            "product_urls": list(dict.fromkeys(product_urls)),
            "parent_tweet_id": parent_id,
            "conversation_id": conversation_id,
            "is_original": is_original,
            "is_retweet": is_retweet,
            "is_quote_tweet": bool(gql.get("is_quote_tweet")),
            "is_promoted": bool(entry.get("promoted")),
            "comments": [],
        }

    def _refresh_focal_from_entry(self, entry: dict[str, Any], post: dict) -> None:
        """Update a post from its own entry on its post page (new UI)."""
        fresh = self._post_from_entry(entry)
        if fresh.get("engagement"):
            post["engagement"] = {**(post.get("engagement") or {}), **fresh["engagement"]}
        if fresh.get("comments_disabled") is not None:
            post["comments_disabled"] = fresh["comments_disabled"]
        if entry.get("replying_to"):
            # The post page shows "Replying to @...": it is a reply that the
            # search listed, not an original post.
            post["is_original"] = False
            post["conversation_id"] = fresh.get("conversation_id") if fresh.get(
                "conversation_id") != post["post_id"] else None

    async def _article_status(self, article: Locator) -> tuple[str | None, str | None]:
        post_id = None
        post_url = None
        for link in await article.locator("a[href*='/status/']").all():
            href = await link.get_attribute("href")
            match = re.search(r"/status/(\d+)", href or "")
            if not match:
                continue
            candidate = (
                match.group(1),
                urljoin(self.cfg.base_url.rstrip("/") + "/", href or ""),
            )
            if post_id is None:
                post_id, post_url = candidate
            if await link.locator("time").count():
                return candidate
        return post_id, post_url

    async def _loggable_tweet_id(self, article: Locator) -> str:
        try:
            return (await self._article_status(article))[0] or "unknown"
        except Exception as exc:
            _log.error("event=twitter_tweet_id_lookup_failed error=%s", exc)
            return "unknown"

    async def _extract_post(self, article: Locator) -> dict | None:
        post_id, post_url = await self._article_status(article)
        if not post_id or not post_url:
            return None
        gql = getattr(self, "_gql_tweets", {}).get(post_id) or {}

        # Text: GraphQL full_text/note_tweet is complete (the DOM truncates long
        # posts behind "Show more"); the DOM is the fallback. Media-only or
        # emoji-only posts legitimately have no text and are still kept.
        text = ""
        text_locator = article.locator("[data-testid='tweetText']")
        if await text_locator.count():
            try:
                text = (await text_locator.first.inner_text(timeout=3_000)).strip()
            except PlaywrightTimeoutError:
                text = ""
        context_locator = article.locator("[data-testid='socialContext']")
        social_context = (
            (await context_locator.first.inner_text(timeout=1_000)).strip()
            if await context_locator.count()
            else ""
        )
        context_lower = social_context.casefold()
        is_retweet = bool(gql.get("is_retweet")) or any(
            marker in context_lower for marker in ("retweeted", "reposted")
        )
        is_promoted = "promoted" in context_lower or "promoted" in context_lower.split()
        if await article.locator('span:has-text("Promoted")').count():
            is_promoted = True
        is_quote_tweet = bool(gql.get("is_quote_tweet"))
        if await article.locator('[data-testid="quoteTweet"]').count():
            is_quote_tweet = True

        user_block = article.locator("[data-testid='User-Name']")
        author_text = (
            await user_block.first.inner_text()
            if await user_block.count()
            else ""
        )
        handle_match = re.search(r"@([A-Za-z0-9_]+)", author_text)
        author_handle = (handle_match.group(1) if handle_match else None) or gql.get("author_handle")
        author_name = (
            (author_text.splitlines()[0].strip() if author_text and author_text.splitlines() else None)
            or gql.get("author_name")
        )
        if not author_handle:
            for link in await article.locator("a[href]").all():
                href = await link.get_attribute("href") or ""
                path = urlparse(href).path.strip("/")
                if re.fullmatch(r"[A-Za-z0-9_]{1,15}", path):
                    author_handle = path
                    author_name = (await link.inner_text()).strip() or author_name
                    break

        time_element = article.locator("time").first
        published_at = (
            await time_element.get_attribute("datetime") if await time_element.count() else None
        ) or gql.get("published_at")
        metrics: dict[str, int] = {}
        if self.cfg.include_engagement:
            dom_metrics, dom_complete = await self._engagement(article)
            metrics = _merge_engagement_counts(
                dom_metrics, gql.get("engagement") or {}, dom_is_complete=dom_complete
            )

        images: list[str] = []
        if self.cfg.include_images:
            images = list(gql.get("images") or [])
            dom_images = await article.locator("img[src*='pbs.twimg.com/media']").evaluate_all(
                "(nodes) => nodes.map((node) => node.src).filter(Boolean)"
            )
            images.extend(dom_images)

        videos: list[str] = []
        gifs: list[str] = []
        if self.cfg.include_videos:
            videos = list(gql.get("videos") or [])
            gifs = list(gql.get("gifs") or [])
            dom_videos = await article.locator("video").evaluate_all(
                "(nodes) => nodes.map((node) => {"
                "  const src = node.currentSrc || node.src || '';"
                "  return (src && !src.startsWith('blob:')) ? src : (node.poster || '');"
                "}).filter(Boolean)"
            )
            if not videos:
                videos.extend(dom_videos)

        media_items = list(gql.get("media") or [])
        if self.cfg.include_images:
            media_items.extend(
                {"media_type": "image", "url": url, "thumbnail_url": None}
                for url in images
            )
        if self.cfg.include_videos:
            media_items.extend(
                {"media_type": "video", "url": url, "thumbnail_url": None}
                for url in videos
            )
            media_items.extend(
                {"media_type": "gif", "url": url, "thumbnail_url": None}
                for url in gifs
            )
        unique_media: list[dict[str, Any]] = []
        seen_media: set[tuple[str, str]] = set()
        for item in media_items:
            key = (str(item.get("media_type")), str(item.get("url")))
            if key[1] and key not in seen_media:
                seen_media.add(key)
                unique_media.append(item)
        dom_alt_texts = await article.locator(
            "img[src*='pbs.twimg.com/media'][alt]"
        ).evaluate_all("(nodes) => nodes.map((node) => node.alt).filter(Boolean)")
        media_alt_texts = list(
            dict.fromkeys([*(gql.get("media_alt_texts") or []), *dom_alt_texts])
        )

        product_urls: list[str] = []
        if self.cfg.include_product_urls:
            product_urls = list(gql.get("product_urls") or [])
            link_infos = await article.locator("a[href]").evaluate_all(
                "(nodes) => nodes.map((node) => ({"
                "  href: node.href || '',"
                "  text: (node.innerText || '').trim(),"
                "  title: (node.getAttribute('title') || '').trim()"
                "}))"
            )
            for info in link_infos:
                href = info.get("href") or ""
                parsed = urlparse(href)
                if parsed.scheme in {"http", "https"} and parsed.hostname not in _TWITTER_HOSTS:
                    product_urls.append(urljoin(self.cfg.base_url, href))
                elif parsed.hostname == "t.co":
                    for candidate in (info.get("title"), info.get("text")):
                        norm = _normalize_external_url(candidate)
                        if norm:
                            product_urls.append(norm)
                            break

        if not self.cfg.include_engagement:
            metrics = {}
        gql_user = self._gql_users.get((author_handle or "").casefold(), {})
        conversation_id = (
            str(gql["conversation_id"]) if gql.get("conversation_id") is not None else None
        )

        return {
            "post_id": post_id,
            "url": post_url,
            "text": gql.get("text") or text,
            "comments_disabled": gql.get("comments_disabled"),
            "media_alt_texts": media_alt_texts,
            "author_name": author_name,
            "author_handle": author_handle,
            "author_user_id": gql.get("author_user_id"),
            "author_url": f"{self.cfg.base_url.rstrip('/')}/{author_handle}" if author_handle else None,
            "author_followers": (
                gql.get("author_followers")
                if gql.get("author_followers") is not None
                else gql_user.get("follower_count")
            ),
            "author_following_count": (
                gql_user.get("following_count")
                if gql_user.get("following_count") is not None
                else gql.get("author_following_count")
            ),
            "author_posts_count": (
                gql_user.get("posts_count")
                if gql_user.get("posts_count") is not None
                else gql.get("author_posts_count")
            ),
            "author_profile": dict(gql_user) or None,
            "published_at": published_at,
            "engagement": metrics,
            "images": list(dict.fromkeys(images)),
            "videos": list(dict.fromkeys(videos)),
            "gifs": list(dict.fromkeys(gifs)),
            "media": unique_media,
            "product_urls": list(dict.fromkeys(product_urls)),
            "parent_tweet_id": gql.get("in_reply_to_status_id"),
            "conversation_id": conversation_id,
            "is_original": (
                not gql.get("in_reply_to_status_id")
                and conversation_id == post_id
                and not is_retweet
                and "replying to @" not in context_lower
            ),
            "is_retweet": is_retweet,
            "is_quote_tweet": is_quote_tweet,
            "is_promoted": is_promoted,
            "comments": [],
        }

    @staticmethod
    async def _engagement(article: Locator) -> tuple[dict[str, int], bool]:
        """Counts X renders for this article's own action bar.

        Returns ``(metrics, complete)``. ``complete`` is True when the action
        bar's ``role=group`` aria-label was read: X lists every non-zero metric
        there as an exact integer, so a metric missing from it is a real 0.
        Otherwise per-button / analytics-link labels are used and missing
        metrics stay unknown.
        """
        labels = await article.evaluate(
            """root => {
                const own = el => el.closest('article') === root;
                const group = Array.from(root.querySelectorAll('[role="group"][aria-label]'))
                    .find(own);
                const parts = Array.from(root.querySelectorAll(
                        'button[aria-label], a[aria-label][href*="/analytics"]'))
                    .filter(own)
                    .map(el => el.getAttribute('aria-label'))
                    .filter(Boolean);
                return {group: group ? group.getAttribute('aria-label') : null, parts};
            }"""
        )
        group_label = (labels or {}).get("group")
        if group_label and group_label.strip():
            metrics = _metrics_from_label(group_label)
            for key in ("comments", "reposts", "likes", "bookmarks"):
                metrics.setdefault(key, 0)
            # Views are absent from the label (not zero) when X hides them.
            return metrics, True
        metrics: dict[str, int] = {}
        for label in (labels or {}).get("parts") or []:
            for key, value in _metrics_from_label(label).items():
                metrics.setdefault(key, value)
        return metrics, False
