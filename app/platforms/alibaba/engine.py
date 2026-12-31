
from __future__ import annotations

import asyncio
import copy
import hashlib
import itertools
import json
import random
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from playwright.async_api import Page, async_playwright
from playwright_stealth import Stealth

from app.captcha.manager import CaptchaUnresolvedError, captcha_manager
from app.core.exceptions import JobCancelledError
from app.core.logging import get_logger
from app.orchestrator.cancellation import raise_if_cancelled
from app.platforms import access_challenge
from app.platforms.alibaba import parsing, scripts
from app.platforms.browser import proxy_settings
from app.platforms.browser_launch import with_chrome_fallback
from app.platforms.alibaba.parsing import product_id_from_href

_log = get_logger("alibaba.engine")
_stealth = Stealth()


class BlockedError(Exception):
    """CAPTCHA/slider could not be cleared (headless, or nobody solved it in time).
    Fatal for the run: further pages would hit the same block."""


class PageLoadError(Exception):
    """A page failed to load after all retries."""


class BrowserClosedError(Exception):
    """The browser/context went away (closed window, crash). Not retryable."""


_FATAL = (BlockedError, BrowserClosedError)

# Upper bound on reviews read from one review-API payload. Pagination collects
# across pages; this only guards a single page's parse, so it's set high to
# avoid truncating a large single-page review set.
_MAX_API_REVIEWS_PER_PAGE = 500


def _is_closed_error(exc: Exception) -> bool:
    return "has been closed" in str(exc) or exc.__class__.__name__ == "TargetClosedError"

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36 Edg/136.0.0.0",
]
VIEWPORTS = [
    {"width": 1920, "height": 1080},
    {"width": 1440, "height": 900},
    {"width": 1536, "height": 864},
]

_SORT_MAP = {
    "relevance": "relevance",
    "price_asc": "price-asc",
    "price_desc": "price-desc",
    "rating": "relevance",
    "newest": "relevance",
}
_PAGE_KEYS = ("pageno", "pagenum", "pagenumber", "page", "currentpage",
              "currentpagenum", "currentpagenumber", "pageindex",
              "beginpage", "curpage", "pagestart")
# Offset/cursor-style pagination: an index into the result set that advances by
# the page size each page (start=0,20,40...), rather than a 1-based page number.
_OFFSET_KEYS = ("start", "offset", "from", "startindex", "beginindex", "fromindex", "startrow")
_PAGESIZE_KEYS = ("pagesize", "size", "limit", "rows", "num", "pagecount", "ps")
# Alibaba-specific phrases/markers not already in the shared baseline.
_EXTRA_CAPTCHA_TEXT = ("nc_iconfont-load",)
_EXTRA_CAPTCHA_URL = ("/trade/search/verify",)
_REVIEW_NEXT_SELS = (
    '[class*="review"] [class*="pagination"] [class*="next"]',
    '[class*="review-layout"] [aria-label*="Next" i]',
    '[class*="review"] button[aria-label*="Next" i]',
    '[class*="review"] [class*="pagination-next"]',
    '[class*="comet-pagination-next"]',
    '[class*="review"] a[aria-label*="Next" i]',
)
_FEEDBACK_BLOCK_RE = re.compile(
    r"adata\.alibaba|/[0-9]+\.gif|sc\.ma\.|\.gif(\?|$)|beacon|analytics|gtm|"
    r"doubleclick|log\.alibaba|mmstat|/wdm/|hm\.baidu",
    re.I,
)
# Independent of feedback_page_cap (an absolute count ceiling, not a rate
# cap): a bulk API replay of up to feedback_page_cap (200) requests has no
# human-browsing analogue even when each individual request is paced via
# _throttle(), so an extra cooldown is inserted every this many pages to cap
# the *sustained* request rate too.
_FEEDBACK_COOLDOWN_EVERY = 25
_FEEDBACK_COOLDOWN_SECONDS = (8.0, 15.0)

@dataclass
class EngineConfig:
    search_text: str
    sort_by: str = "relevance"
    filter_verified: bool = False
    filter_trade_assurance: bool = False
    min_price: float | None = None
    max_price: float | None = None
    min_quantity: int | None = None
    include_sponsored: bool = True
    exclude_keywords: list[str] = field(default_factory=list)

    max_pages: int = 1
    max_products: int = 20
    fetch_reviews: bool = True
    # Raises concurrency for parsing/extraction only -- _throttle() still
    # serializes all navigation through one shared lock (see _throttle()).
    review_concurrency: int = 3
    feedback_concurrency: int = 2
    verified_reviews_only: bool = False
    max_retries: int = 3
    min_delay_seconds: float = 1.2
    max_delay_seconds: float = 2.5
    # Hard cap on the API-paginated feedback loops, so a review API returning
    # subtly-reordered duplicate content each page (no stable id) can't loop
    # forever and starve a feedback_concurrency slot. Reaching it is reported
    # via stop_reason ("reached max pages"), never treated as "all collected."
    feedback_page_cap: int = 200

    headless: bool = False
    browser_channel: str = "chrome"
    chrome_profile_dir: str | None = None
    nav_timeout_ms: int = 90_000
    captcha_wait_seconds: int = 300
    # The orchestrator's job_id, so a CAPTCHA pause is attributable to a job
    # in app/captcha/'s operator-facing challenge list.
    job_id: str = ""
    debug_dir: str | None = None
    # Request-level filter (price overlap, verified/country/type of supplier,
    # MOQ, ...). Alibaba ignores the search URL refinements, so without this
    # the first max_products cards were scraped and then all dropped by the
    # adapter, leaving an empty export. Evaluated on detailData before the
    # review crawl; max_products counts only products that pass.
    accept: Callable[[dict], bool] | None = None

def _build_search_url(cfg: EngineConfig, page: int) -> str:
    params: dict[str, str] = {
        "fsb": "y",
        "IndexArea": "product_en",
        "SearchText": cfg.search_text,
    }
    if page > 1:
        params["page"] = str(page)
    filters = (["ta"] if cfg.filter_trade_assurance else []) + (
        ["verified"] if cfg.filter_verified else []
    )
    if filters:
        params["filter"] = "%2C".join(filters)
    if cfg.min_price is not None:
        params["minPrice"] = str(cfg.min_price)
    if cfg.max_price is not None:
        params["maxPrice"] = str(cfg.max_price)
    if cfg.min_quantity is not None:
        params["minQuantity"] = str(cfg.min_quantity)
    params["sortType"] = _SORT_MAP.get(cfg.sort_by, "relevance")
    return "https://www.alibaba.com/trade/search?" + urllib.parse.urlencode(params, safe="%")

def _raw_review_items(payload: dict) -> list:
    candidates = []

    def _walk(node, depth=0):
        if depth > 6 or not isinstance(node, (dict, list)):
            return
        if isinstance(node, list):
            for item in node:
                _walk(item, depth + 1)
        else:
            for key in ("feedbackList", "reviewList", "evaluateList",
                        "commentList", "rateList", "feedbacks"):
                val = node.get(key)
                if isinstance(val, list) and val and isinstance(val[0], dict):
                    candidates.append(val)
            for v in node.values():
                _walk(v, depth + 1)

    _walk(payload)
    if not candidates:
        return []
    return max(candidates, key=len)[:_MAX_API_REVIEWS_PER_PAGE]

def _parse_api_reviews(payload: dict) -> dict | None:
    candidates = []

    def _walk(node, depth=0):
        if depth > 6 or not isinstance(node, (dict, list)):
            return
        if isinstance(node, list):
            for item in node:
                _walk(item, depth + 1)
        else:
            for key in ("feedbackList", "reviewList", "evaluateList",
                        "commentList", "data", "result", "list", "items"):
                val = node.get(key)
                if isinstance(val, list) and len(val) > 0 and isinstance(val[0], dict):
                    candidates.append((key, val))
            for v in node.values():
                _walk(v, depth + 1)

    _walk(payload)
    if not candidates:
        return None

    best = max(candidates, key=lambda kv: len(kv[1]))
    items = best[1]
    reviews = []
    for item in items[:_MAX_API_REVIEWS_PER_PAGE]:
        def s(k):
            return str(item.get(k, "N/A")).strip() or "N/A"

        raw_star = item.get("starNum") or item.get("star") or item.get("score") or item.get("rating")
        stars = str(raw_star) if raw_star is not None else "N/A"
        media = item.get("feedbackMedia") or item.get("images") or item.get("mediaList") or []
        imgs, vids = [], []
        for mo in media:
            if isinstance(mo, dict):
                u = mo.get("url") or mo.get("src") or mo.get("imageUrl") or mo.get("videoUrl")
            else:
                u = mo
            if not isinstance(u, str) or not u.startswith("http"):
                continue
            is_video = (isinstance(mo, dict) and (mo.get("videoUrl") or str(mo.get("type", "")).lower() == "video")) \
                or re.search(r"\.(mp4|webm|mov|m3u8)(\?|$)", u, re.I)
            (vids if is_video else imgs).append(u)

        reviews.append({
            "reviewer": s("buyerName") if item.get("buyerName") else s("reviewerName") if item.get("reviewerName") else s("memberName") if item.get("memberName") else "N/A",
            "country": s("countryCode") if item.get("countryCode") else s("country") if item.get("country") else "N/A",
            "date": s("postDate") if item.get("postDate") else s("gmtCreate") if item.get("gmtCreate") else s("date") if item.get("date") else "N/A",
            "stars": stars,
            "text": s("feedback") if item.get("feedback") else s("content") if item.get("content") else s("reviewContent") if item.get("reviewContent") else s("comment") if item.get("comment") else "N/A",
            "model_number": s("skuInfo") if item.get("skuInfo") else s("goodsSku") if item.get("goodsSku") else s("sku") if item.get("sku") else "N/A",
            "verified_purchase": bool(item.get("verifiedPurchase") or item.get("isVerified")),
            "repeat_buyer": bool(item.get("repeatBuyer") or item.get("isRepeat")),
            "review_media": {"images": imgs, "videos": vids},
        })

    def _has_content(r):
        return (r["reviewer"] != "N/A" or r["text"] != "N/A" or r["date"] != "N/A"
                or r["stars"] != "N/A" or r["review_media"]["images"] or r["review_media"]["videos"])

    reviews = [r for r in reviews if _has_content(r)]
    if not reviews:
        return None

    overall = payload.get("avgStar") or payload.get("avgScore") or payload.get("totalStar") or "N/A"
    total = payload.get("totalCount") or payload.get("total") or len(reviews)
    return {
        "overall_rating": str(overall),
        "tabs": {},
        "reviews": reviews,
        "total_reviews": int(total) if str(total).isdigit() else len(reviews),
        "_source": "api",
    }

def _item_key(it: dict) -> str:
    for k in ("feedbackId", "id", "reviewId", "evaluateId", "gmtCreate", "feedbackTime"):
        v = it.get(k)
        if v:
            return f"{k}:{v}"
    # No native id: key on a stable content subset (reviewer+date+text,
    # mirroring parsing.py's own field-name fallbacks for the same raw shape)
    # hashed in full, rather than a 200-char prefix of sorted JSON -- a prefix
    # can collide across distinct reviews whose first ~200 serialized chars
    # happen to coincide, or miss the same review re-served with a different
    # set of present fields shifting what lands in that prefix.
    def _pick(*keys: str):
        for key in keys:
            v = it.get(key)
            if v not in (None, "", []):
                return v
        return None

    stable = (
        _pick("buyerName", "memberName", "displayName", "nickName", "buyerNickName", "reviewerName"),
        _pick("gmtCreate", "postDate", "feedbackDate", "createTime", "date", "orderCompleteTime"),
        _pick("content", "feedback", "feedbackContent", "reviewContent", "comment", "translatedContent"),
    )
    if any(v is not None for v in stable):
        digest = hashlib.sha256("|".join(str(v) for v in stable).encode()).hexdigest()
        return f"stable:{digest}"
    return "raw:" + hashlib.sha256(json.dumps(it, sort_keys=True).encode()).hexdigest()

def _page_size_from(mapping: dict) -> int | None:
    """Positive page size declared in a query/form mapping (``parse_qs`` shape),
    used to turn a logical page number into an offset for offset-style APIs."""
    for k, v in mapping.items():
        if k.lower() in _PAGESIZE_KEYS and v and str(v[0]).strip().isdigit():
            n = int(v[0])
            if n > 0:
                return n
    return None


def _advance_params(mapping: dict, page_no: int) -> bool:
    """Advance a query/form mapping (``parse_qs`` shape) to ``page_no`` in place.
    Handles both 1-based page-number params and offset/cursor params
    (``start``/``offset`` + ``pageSize``). Returns True when something changed."""
    for k in list(mapping):
        if k.lower() in _PAGE_KEYS:
            mapping[k] = [str(page_no)]
            return True
    size = _page_size_from(mapping)
    if size:
        for k in list(mapping):
            if k.lower() in _OFFSET_KEYS and mapping[k] and str(mapping[k][0]).strip().lstrip("-").isdigit():
                mapping[k] = [str((page_no - 1) * size)]
                return True
    return False


def _advance_obj(obj: dict, page_no: int) -> bool:
    """Same as ``_advance_params`` for a decoded JSON post body (scalar values)."""
    for k in list(obj):
        if k.lower() in _PAGE_KEYS:
            obj[k] = page_no
            return True
    size = None
    for k in obj:
        if k.lower() in _PAGESIZE_KEYS and str(obj.get(k)).strip().isdigit():
            n = int(obj[k])
            if n > 0:
                size = n
                break
    if size:
        for k in list(obj):
            if k.lower() in _OFFSET_KEYS and str(obj.get(k)).strip().lstrip("-").isdigit():
                obj[k] = (page_no - 1) * size
                return True
    return False


def _next_request(url: str, post_data, page_no: int):
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    if _advance_params(qs, page_no):
        new_q = urllib.parse.urlencode({k: v[0] for k, v in qs.items()}, safe="%,")
        return urllib.parse.urlunparse(parsed._replace(query=new_q)), post_data
    if post_data:
        try:
            obj = json.loads(post_data)
            if isinstance(obj, dict) and _advance_obj(obj, page_no):
                return url, json.dumps(obj)
        except Exception:
            pass
        if "=" in post_data:
            fqs = urllib.parse.parse_qs(post_data, keep_blank_values=True)
            if _advance_params(fqs, page_no):
                return url, urllib.parse.urlencode({k: v[0] for k, v in fqs.items()})
    return None, None

def _dom_review_key(r: dict) -> tuple:
    return (str(r.get("reviewer", "")).strip(),
            str(r.get("date", "")).strip(),
            str(r.get("text", ""))[:60].strip())

def _review_content_key(r: dict) -> tuple:
    """Content identity for union/de-dup across review tabs: the native review
    id when present, otherwise reviewer + date + text (same basis as
    ``_dom_review_key``). Lets several product-review tabs be merged without
    re-adding the same physical review."""
    rid = r.get("review_id") or r.get("id")
    if rid not in (None, "", "N/A"):
        return ("id", str(rid))
    return ("c",) + _dom_review_key(r)

def _dom_review_has_content(r: dict) -> bool:
    media = r.get("review_media", {})
    return (r.get("reviewer", "N/A") != "N/A" or r.get("text", "N/A") != "N/A"
            or r.get("date", "N/A") != "N/A" or r.get("stars", "N/A") != "N/A"
            or media.get("images") or media.get("videos"))

def _feedback_key(r: dict) -> tuple:
    return (str(r.get("reviewer", "")).strip(),
            str(r.get("date", "")).strip(),
            str(r.get("text", ""))[:60].strip())

def _feedback_first_id(items: list) -> str | None:
    for r in items:
        if not (r.get("reviewer", "N/A") == "N/A" and r.get("text", "N/A") == "N/A"):
            return f'{r.get("reviewer", "")}|{r.get("date", "")}'
    return None

def _classify_review_tab(label: str) -> str:
    low = label.lower()
    if any(k in low for k in ("store", "supplier", "company", "seller")):
        return "store_reviews"
    return "product_reviews"

_YEARS_ACTIVE_RE = re.compile(r"\d+\+?\s*yrs?", re.IGNORECASE)
_PRICE_LIKE_RE = re.compile(r"[₹$€£¥]|\d[\d,]*\.\d")


def _clean_years_active(raw: str) -> str:
    """The card's "years active" element sometimes also contains a nested
    country-flag/code node (e.g. a supplier badge rendering both in one
    container) with no separating whitespace in the DOM text, so the plain
    ``textContent`` read in scripts.py yields a mashed string like
    "1 yrCN" instead of "1 yr". Keep only the leading "<n> yr(s)" portion,
    discarding whatever (if anything) got concatenated onto it."""
    if not raw or raw == "N/A":
        return "N/A"
    m = _YEARS_ACTIVE_RE.search(raw)
    return m.group(0) if m else "N/A"


def _clean_country(raw: str) -> str:
    """The card's country selector (``[class*="origin"]`` etc.) occasionally
    matches an unrelated "original price" element instead of a supplier's
    country of origin -- that only ever happens on the generic fallback
    selectors (a narrower, confirmed-correct match like
    ``.search-card-e-company`` never collides with pricing markup), so a
    result that looks like a price is discarded rather than stored as
    nonsense data."""
    if not raw or raw == "N/A":
        return "N/A"
    return "N/A" if _PRICE_LIKE_RE.search(raw) else raw


def _build_model(r: dict, ts: str) -> dict:
    pid = product_id_from_href(r["href"])
    if r["verified"]:
        vstatus = "Verified"
    elif r["gold"]:
        vstatus = "Gold Supplier"
    else:
        vstatus = "Standard"
    return {
        "product_details": {
            "product_id": pid,
            "product_name": r["title"],
            "price_range": r["price"],
            "moq": r["moq"],
            "date_posted": r["date_posted"],
            "product_detail_url": r["href"],
            "scraped_at": ts,
            "media": {"images": r["images"], "videos": r["videos"]},
        },
        "reviews": {
            "product_reviews": {"product_id": pid, "rating": r["rating"], "review_count": r["review_count"]},
            "supplier_reviews": {
                "response_rate": r["response_rate"],
                "trade_assurance": r["trade_assurance"],
                "trust_score": r["trust_score"],
            },
            "detailed_reviews": None,
        },
        "supplier_details": {
            "card_name": r["supplier"],
            "verification_status": vstatus,
            "country": _clean_country(r["country"]),
            "years_active": _clean_years_active(r["years_active"]),
            "gold_supplier": r["gold"],
        },
        "is_sponsored": r.get("is_sponsored", False),
    }

class AlibabaEngine:
    def __init__(self, cfg: EngineConfig):
        self.cfg = cfg
        self.pages_processed = 0
        self.failures: list[dict] = []  # {"product_id", "error"} per failed detail page
        self.skipped: dict[str, int] = {"sponsored": 0, "excluded_keyword": 0, "duplicate": 0}
        self.aborted: str | None = None  # why the run stopped early, if it did
        self._closed = False
        # Hostnames confirmed+handled as CAPTCHA-blocked this run (see
        # _wait_for_captcha_clear), keyed by host rather than one process-wide
        # flag: concurrent checkpoints hitting the SAME host (the product
        # detail page, bulk feedback-API pagination, store-feedback DOM
        # pagination, ...) would otherwise each separately rediscover the
        # same block and run the full detect-notify-handle cycle again,
        # which is how 2 products on one host once surfaced 15+ separate
        # CAPTCHA prompts for what was really one block -- but Alibaba's
        # per-seller feedback pages (each on its own subdomain, e.g.
        # ``<seller>.en.alibaba.com``) were observed to be challenged and
        # cleared independently of each other and of the main search host,
        # not all-or-nothing for the whole session: latching a single
        # process-wide flag the first time ANY host is blocked was starving
        # every other, unrelated seller's page for the rest of the run even
        # though only that one host was ever actually confirmed blocked --
        # forcing a full job pause-and-retry per remaining seller instead of
        # the run simply continuing on to the next, unaffected one.
        self._blocked_hosts: set[str] = set()
        # Hosts already looked up in the cross-run cooldown store
        # (IncrementalStore.host_recently_blocked) this run -- avoids a DB
        # round-trip on every single navigation to a host already cleared.
        self._cooldown_checked: set[str] = set()
        # Serializes the detect-and-notify sequence in _wait_for_captcha_clear
        # so concurrent checkpoints (review_concurrency/product_concurrency >
        # 1) can't all observe their host as not-yet-blocked and each run
        # their own full handle_challenge() call before the first one has had
        # a chance to set it -- several `await`s sit between that check and
        # the flag being set, which a plain bool can't close by itself. Two
        # distinct blocked URLs discovered within milliseconds of each other
        # (two different seller/product pages, not a duplicate of the same
        # one) were observed to each mint their own challenge this way, even
        # with job_coordinator's own dedup in place (that check has the same
        # race: both callers can see "no existing pending challenge" before
        # either has finished creating one).
        self._captcha_lock = asyncio.Lock()
        self._feedback_cache: dict = {}
        self._feedback_inflight: dict = {}
        self._feedback_sem = asyncio.Semaphore(max(1, cfg.feedback_concurrency))
        # Deliberately one process-wide lock, not one per worker -- see
        # _throttle() for why.
        self._nav_lock = asyncio.Lock()
        self._last_nav = 0.0
        self.reviews_incomplete = 0  # products whose extracted reviews < the reported count
        self.rejected_by_filters = 0  # products dropped by cfg.accept during the crawl
        # Optional orchestrator hooks (incremental storage / resume); see
        # app.storage.incremental.
        self.hooks = None
        self.emit_filter = None  # adapter post-filter: products it would drop are not stored

    def resume_signature(self) -> str:
        """Short hash of every setting that changes WHAT is collected for a
        product (mirrors FlipkartEngine.resume_signature). Resume only skips
        a product an earlier run finished with the SAME settings: a product
        scraped yesterday with a different price range, verified-only
        switch or sponsored inclusion is scraped again instead of being
        silently skipped."""
        cfg = self.cfg
        parts = {
            "search_text": cfg.search_text.lower().strip(),
            "sort_by": cfg.sort_by,
            "min_price": cfg.min_price, "max_price": cfg.max_price,
            "min_quantity": cfg.min_quantity,
            "include_sponsored": cfg.include_sponsored,
            "exclude_keywords": sorted(k.lower() for k in cfg.exclude_keywords if k),
            "fetch_reviews": cfg.fetch_reviews,
            "verified_reviews_only": cfg.verified_reviews_only,
            "filter_verified": cfg.filter_verified,
            "filter_trade_assurance": cfg.filter_trade_assurance,
        }
        raw = json.dumps(parts, sort_keys=True, default=str)
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    async def _already_completed(self, product_id: str) -> bool:
        """Resume: a product an earlier run finished (recently) WITH THE SAME
        settings (see resume_signature) is not scraped again. Alibaba's
        search cards already carry the real product_id (same as Amazon/
        Flipkart), so this is checked before the detail/review fetch even
        starts -- a true skip, not a best-effort guess."""
        if self.hooks is None or not product_id:
            return False
        try:
            done = await self.hooks.product_completed(
                "alibaba", product_id, signature=self.resume_signature())
        except Exception as exc:
            _log.warning("event=resume_check_failed product_id=%s error=%s", product_id, exc)
            return False
        if done:
            _log.info("event=product_skipped_completed product_id=%s", product_id)
        return bool(done)

    async def _emit(self, model: dict) -> None:
        """Hand a finished product to incremental storage; never fails the
        run. Only a GENUINELY complete product (full detail page fetched,
        store feedback not left blocked mid-run) is marked resume-complete
        -- model["resume_signature"] is deliberately left unset for a
        failed/skipped/partially-blocked one, so IncrementalStore._flush
        never calls mark_completed for it and a later resume retries it
        instead of silently treating missing data as done forever."""
        if self.hooks is None:
            return
        try:
            if self.emit_filter is not None and not self.emit_filter(model):
                return
            if model.get("detail_status") == "ok" and not model.get("store_feedback_blocked"):
                model["resume_signature"] = self.resume_signature()
            await self.hooks.product_scraped("alibaba", model)
        except Exception as exc:
            pid = (model.get("product_details") or {}).get("product_id")
            _log.warning("event=incremental_store_failed product_id=%s error=%s", pid, exc)

    @staticmethod
    def _detail_verification(supplier: dict, seller: dict | None) -> str | None:
        seller = seller or {}
        # companyHasPassAssessment is Alibaba's actual supplier-verification/
        # assessment program signal (scraped in scripts.SELLER_JS alongside
        # accountIsGoldPlusSupplier, but previously never read here).
        # accountIsGoldPlusSupplier is a *paid membership tier*, not proof of
        # verification -- treating it as "Verified" could mislabel a
        # Gold-Plus-but-unverified supplier and feed that straight into
        # verified_supplier_only filtering.
        assessed = seller.get("companyHasPassAssessment")
        gold_plus = seller.get("accountIsGoldPlusSupplier")
        if isinstance(assessed, bool):
            if assessed:
                return "Verified"
            return "Gold Plus Supplier" if gold_plus else (
                "Gold Supplier" if supplier.get("gold_supplier") else "Standard")
        if isinstance(gold_plus, bool):
            # No real verification/assessment signal was scraped for this
            # supplier -- label the Gold Plus membership distinctly rather
            # than claim "Verified" with nothing to back it.
            return "Gold Plus Supplier" if gold_plus else (
                "Gold Supplier" if supplier.get("gold_supplier") else "Standard")
        return None

    def _preview(self, m: dict, rv: dict) -> dict:

        sup = dict(m.get("supplier_details") or {})
        status = self._detail_verification(sup, rv.get("seller"))
        if status:
            sup["verification_status"] = status
        return {**m, "supplier_details": sup, "seller_native": rv.get("seller"),
                "product_ex": rv.get("product_ex")}

    def _review_pages(self, cap: int | None = None):

        return itertools.count() if cap is None else range(max(0, cap))

    async def _throttle(self) -> None:
        """Every page.goto()-equivalent call across this whole engine instance
        (search pages, product detail pages, review/feedback pagination) waits
        on this one shared lock, intentionally: a single global navigation
        budget, not a per-worker one. cfg.review_concurrency/
        feedback_concurrency control how many *workers* run at once, but every
        one of them still funnels its actual navigations through here one at
        a time -- so raising those settings adds idle workers waiting on this
        gate, not additional navigation throughput."""
        async with self._nav_lock:
            loop = asyncio.get_event_loop()
            gap = random.uniform(self.cfg.min_delay_seconds, self.cfg.max_delay_seconds)
            wait = gap - (loop.time() - self._last_nav)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_nav = loop.time()

    @staticmethod
    def _context_options() -> dict:

        return {
            "locale": "en-US",
            "timezone_id": "America/New_York",
            "extra_http_headers": {"Accept-Language": "en-US,en;q=0.9"},
        }

    async def _new_context(self, browser):
        return await browser.new_context(
            user_agent=random.choice(USER_AGENTS),
            viewport=random.choice(VIEWPORTS),
            locale="en-US",
            timezone_id="America/New_York",
            java_script_enabled=True,
            extra_http_headers={
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": "gzip, deflate, br",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
                "Connection": "keep-alive",
                "Upgrade-Insecure-Requests": "1",
            },
        )

    async def _new_page(self, ctx) -> Page:
        page = await ctx.new_page()
        await _stealth.apply_stealth_async(page)
        return page

    async def _wait_network_idle(self, page, timeout_ms: int = 3_000) -> None:
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout_ms / 1000
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
        except Exception:
            pass
        last, stable_since = -1, None
        while loop.time() < deadline:
            try:
                n = await page.evaluate("document.getElementsByTagName('*').length")
            except Exception:
                return
            if n == last:
                if stable_since is None:
                    stable_since = loop.time()
                elif (loop.time() - stable_since) * 1000 >= 500:
                    return
            else:
                last, stable_since = n, None
            await asyncio.sleep(0.15)

    async def _scroll_page(self, page: Page) -> None:
        height = await page.evaluate("document.body.scrollHeight") or 5000
        for i in range(1, 6):
            target = int(height * i / 5)
            await page.evaluate(f"window.scrollTo(0, {target})")
            await self._wait_network_idle(page, timeout_ms=2_000)
            new_h = await page.evaluate("document.body.scrollHeight") or height
            if new_h > height:
                height = new_h
        await page.evaluate("window.scrollTo(0, 0)")

    async def _has_captcha(self, page) -> bool:
        if access_challenge.classify_response(
            url=page.url, extra_captcha_url=_EXTRA_CAPTCHA_URL,
        ).status is access_challenge.AccessStatus.CAPTCHA:
            return True
        try:
            if await page.locator("punish-component").count() > 0:
                return True
        except Exception:
            pass
        try:
            action = await page.evaluate("() => window._config_ && window._config_.action")
            if action == "captcha":
                return True
        except Exception:
            pass
        try:
            body = await page.inner_text("body")
            if access_challenge.classify_text(
                body, extra_captcha=_EXTRA_CAPTCHA_TEXT,
            ).status is access_challenge.AccessStatus.CAPTCHA:
                return True
        except Exception:
            pass
        return False

    async def _wait_for_captcha_clear(self, page) -> None:
        host = urllib.parse.urlparse(page.url).hostname or page.url
        if host in self._blocked_hosts:
            # This exact host already confirmed blocked once this run (any
            # checkpoint, any product on it) -- there's nothing to gain by
            # re-checking this page's DOM or re-running the full
            # detect-notify-handle cycle again for the SAME host: that only
            # produced one more (duplicate-suppressed, but still logged/
            # re-waited) CAPTCHA prompt per checkpoint, which is exactly how
            # 2 products on one host once turned into 15+ prompts. Fail fast
            # instead, with no extra request or notification -- but only for
            # this host; a different seller's subdomain gets its own fair
            # attempt, since Alibaba's per-seller feedback pages were
            # observed to be blocked and clearable independently of each
            # other and of the main search/product host.
            raise BlockedError(f"alibaba: {host} already confirmed CAPTCHA-blocked this run")
        if not await self._has_captcha(page):
            return
        async with self._captcha_lock:
            # Re-check both conditions now that the lock is held: another
            # checkpoint on this SAME host may have confirmed the block
            # (nothing left to do but fail fast) or already resolved/cleared
            # it (this page's own apparent block may have been transient)
            # while this task was waiting its turn.
            if host in self._blocked_hosts:
                raise BlockedError(f"alibaba: {host} already confirmed CAPTCHA-blocked this run")
            if not await self._has_captcha(page):
                return
            _log.warning("event=captcha_detected url=%s", page.url[:90])
            await asyncio.sleep(4)  # the slider sometimes clears on its own
            if not await self._has_captcha(page):
                _log.info("event=captcha_cleared")
                return

            async def _clear_check() -> bool:
                return not await self._has_captcha(page)

            # _has_captcha already confirmed this is blocked, via mechanisms
            # (the `punish-component` element, `window._config_.action`) that
            # aren't expressible as a text/URL marker -- checkpoint_kind forces
            # CaptchaDetector to treat it as CAPTCHA without re-deriving that
            # from page text, so there's no risk of a mismatch between the two.
            try:
                await captcha_manager.handle_challenge(
                    platform="alibaba", job_id=self.cfg.job_id, url=page.url,
                    checkpoint_kind="slider_or_punish_challenge",
                    headless=self.cfg.headless, wait_for_clear=_clear_check,
                    wait_seconds=self.cfg.captcha_wait_seconds,
                    # A headless worker has no visible browser to wait on this
                    # in -- notify_only still creates and notifies a real,
                    # resolvable challenge (Action Center/popup) instead of
                    # silently failing with nothing for the user to see or act
                    # on. Resolved out-of-band via alibaba.login_flow, mirroring
                    # amazon.engine._ensure_signed_in.
                    notify_only=self.cfg.headless,
                )
            except CaptchaUnresolvedError as exc:
                # Confirmed unresolved (headless notify_only always lands here;
                # headed mode lands here too once the human's wait times out or
                # they give up) -- latch the breaker for THIS HOST so every
                # other checkpoint and every other concurrently-running
                # product hitting the SAME host stops re-reporting the same
                # block for the rest of this run, instead of each
                # rediscovering it independently. A different host is
                # unaffected and gets its own attempt.
                self._blocked_hosts.add(host)
                if self.hooks is not None:
                    try:
                        await self.hooks.mark_host_blocked("alibaba", host)
                    except Exception as mark_exc:  # best-effort; never fails the scrape
                        _log.warning("event=mark_host_blocked_failed host=%s error=%s", host, mark_exc)
                # Thin wrapper so downstream `except BlockedError` clauses elsewhere
                # in this engine don't need to change.
                raise BlockedError(str(exc)) from exc
            _log.info("event=captcha_cleared")

    async def _goto(self, page, url: str, *, wait_until: str = "domcontentloaded",
                    timeout_ms: int | None = None, settle_ms: int = 0) -> None:

        last_err: Exception | None = None
        attempts = max(1, self.cfg.max_retries)
        for attempt in range(1, attempts + 1):
            if self._closed or page.is_closed():
                raise BrowserClosedError("browser was closed")
            await self._throttle()
            try:
                await page.goto(url, wait_until=wait_until, timeout=timeout_ms or self.cfg.nav_timeout_ms)
                if settle_ms:
                    await self._wait_network_idle(page, timeout_ms=settle_ms)
                await self._wait_for_captcha_clear(page)
                return
            except _FATAL:
                raise
            except Exception as exc:
                if _is_closed_error(exc) or page.is_closed():
                    raise BrowserClosedError("browser was closed") from exc
                last_err = exc
                if attempt < attempts:
                    backoff = 4 * attempt + random.uniform(0, 2)
                    _log.warning("event=load_failed attempt=%d/%d retry_in=%.0fs url=%s error=%s",
                                 attempt, attempts, backoff, url[:100], exc.__class__.__name__)
                    await asyncio.sleep(backoff)
        raise PageLoadError(f"giving up on {url[:120]}: {last_err}")

    def _abort(self, exc: Exception, where: str) -> None:
        self.aborted = self.aborted or f"{exc.__class__.__name__}: {exc}"
        if isinstance(exc, BrowserClosedError):
            self._closed = True
        _log.error("event=run_aborted where=%s reason=%s", where, self.aborted)

    def _keep_card(self, card: dict, seen: set[str]) -> bool:

        pid = product_id_from_href(card["href"])
        if pid in seen:
            self.skipped["duplicate"] += 1
            return False
        seen.add(pid)
        if card.get("is_sponsored") and not self.cfg.include_sponsored:
            self.skipped["sponsored"] += 1
            return False
        title = (card.get("title") or "").lower()
        if any(k.lower() in title for k in self.cfg.exclude_keywords if k):
            self.skipped["excluded_keyword"] += 1
            return False
        return True

    async def _extract_page(self, page: Page, seen: set[str] | None = None) -> tuple[list[dict], int]:

        payload = await page.evaluate(scripts.EXTRACT_JS)
        items = payload["items"]
        seen = set() if seen is None else seen
        kept = [r for r in items if self._keep_card(r, seen)]
        _log.info("event=dom_extract selector=%s containers=%s cards=%d kept=%d",
                  payload["selector"], payload["count"], len(items), len(kept))
        ts = datetime.now(timezone.utc).isoformat()
        return [_build_model(r, ts) for r in kept], len(items)

    async def _wait_review_anchors(self, page) -> None:
        try:
            await page.wait_for_function(
                """() => {
                    const bt = document.body ? document.body.innerText : '';
                    return /verified\\s+purchase/i.test(bt) ||
                           /\\b[A-Za-z]\\*{2,}[a-z]?\\b/.test(bt);
                }""",
                timeout=12_000,
            )
        except Exception:
            pass

    async def _extract_current_reviews(self, page, api_captures):
        native_items: list = []
        feedback_cap = None
        for cap in api_captures:
            got = _raw_review_items(cap["body"])
            if got and len(got) > len(native_items):
                native_items = got
                feedback_cap = cap

        dom = await page.evaluate(scripts.REVIEWS_JS)
        date_posted = dom.get("date_posted", "N/A")
        reviews = [r for r in dom.get("reviews", []) if _dom_review_has_content(r)]
        if reviews:
            return ({"overall_rating": dom.get("overall_rating", "N/A"),
                     "total_reviews": len(reviews), "reviews": reviews,
                     "native_items": native_items, "_source": "dom"},
                    date_posted, feedback_cap)
        for cap in api_captures:
            parsed = _parse_api_reviews(cap["body"])
            if parsed and parsed["reviews"]:
                return ({"overall_rating": parsed["overall_rating"],
                         "total_reviews": parsed["total_reviews"],
                         "reviews": parsed["reviews"],
                         "native_items": native_items, "_source": "api"},
                        date_posted, feedback_cap)
        if native_items:
            return ({"overall_rating": "N/A", "total_reviews": len(native_items),
                     "reviews": [], "native_items": native_items,
                     "_source": "api_native"}, date_posted, feedback_cap)
        return (None, date_posted, feedback_cap)

    async def _collect_all_feedback(self, page, cap: dict, tab_count: int,
                                    target: int = 0) -> tuple[list, int, str]:

        collected: dict[str, dict] = {}
        for it in _raw_review_items(cap["body"]):
            collected[_item_key(it)] = it
        target = max(target or 0, tab_count or 0)

        start_page = None
        parsed = urllib.parse.urlparse(cap["url"])
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        for k, v in qs.items():
            if k.lower() in _PAGE_KEYS and v and v[0].isdigit():
                start_page = int(v[0])
                break
        if start_page is None and cap.get("post_data"):
            try:
                obj = json.loads(cap["post_data"])
                for k, v in (obj.items() if isinstance(obj, dict) else []):
                    if k.lower() in _PAGE_KEYS and str(v).isdigit():
                        start_page = int(v)
                        break
            except Exception:
                pass
        if start_page is None:
            start_page = 1

        headers = {k: v for k, v in (cap.get("headers") or {}).items()
                   if k.lower() not in ("content-length", "host", ":authority", ":method",
                                        ":path", ":scheme", "accept-encoding")}

        page_no = start_page
        empty_streak = 0
        pages = 1
        stop = "reached max pages"
        for _ in self._review_pages(cap=self.cfg.feedback_page_cap):
            page_no += 1
            new_url, new_post = _next_request(cap["url"], cap.get("post_data"), page_no)
            if new_url is None:
                stop = "no pagination parameter in review request"
                break
            if pages and pages % _FEEDBACK_COOLDOWN_EVERY == 0:
                await asyncio.sleep(random.uniform(*_FEEDBACK_COOLDOWN_SECONDS))

            body = None
            block_attempts = max(1, self.cfg.max_retries)
            for block_attempt in range(1, block_attempts + 1):
                try:
                    # Routed through the same pacing gate as every page.goto() --
                    # up to feedback_page_cap (200) requests were firing back-to-
                    # back here with zero pacing, the single highest-request-
                    # volume path in the platform and the most likely trigger for
                    # an IP block/CAPTCHA storm.
                    await self._throttle()
                    resp = await page.context.request.fetch(
                        new_url, method=cap.get("method", "GET"),
                        headers=headers, data=new_post, timeout=20_000)
                    raw_text = await resp.text()
                except Exception as e:
                    _log.warning("event=feedback_page_failed page=%d error=%s", page_no, e)
                    stop = f"error on page {page_no}: {e.__class__.__name__}"
                    break
                # The reverse-engineered API replay previously had no
                # captcha/backoff posture at all -- a block here (CAPTCHA,
                # rate limit, WAF denial) surfaces as a JSON-parse exception
                # below, silently treated as "error on page N" with pagination
                # just stopping. Classified up front instead, using the same
                # posture as page navigation (_wait_for_captcha_clear).
                detection = access_challenge.classify_response(
                    raw_text, status=resp.status, extra_captcha_url=_EXTRA_CAPTCHA_URL,
                    extra_captcha=_EXTRA_CAPTCHA_TEXT,
                )
                if detection.blocked:
                    _log.warning(
                        "event=feedback_blocked page=%d status=%s reason=%s attempt=%d/%d",
                        page_no, resp.status, detection.reason, block_attempt, block_attempts,
                    )
                    await self._wait_for_captcha_clear(page)
                    if block_attempt < block_attempts:
                        await asyncio.sleep(4 * block_attempt + random.uniform(0, 2))
                        continue
                    stop = f"blocked on page {page_no}: {detection.reason}"
                    break
                try:
                    body = json.loads(raw_text)
                except Exception as e:
                    _log.warning("event=feedback_page_parse_failed page=%d error=%s", page_no, e)
                    stop = f"error on page {page_no}: {e.__class__.__name__}"
                break
            if body is None:
                break
            pages += 1
            items = _raw_review_items(body)
            new_added = 0
            for it in items:
                k = _item_key(it)
                if k not in collected:
                    collected[k] = it
                    new_added += 1
            if not items or new_added == 0:
                empty_streak += 1
                if empty_streak >= 2:
                    stop = f"no new reviews on page {page_no}"
                    break
            else:
                empty_streak = 0
        _log.info("event=feedback_paginated collected=%d tab_count=%d target=%d pages=%d stop=%s",
                  len(collected), tab_count, target, pages, stop)
        return list(collected.values()), pages, stop

    async def _open_full_reviews(self, page) -> bool:
        sels = [
            'text=/view all[^<]{0,20}reviews/i',
            'text=/see all[^<]{0,20}reviews/i',
            'text=/view more reviews/i',
            'text=/all \\d[\\d,]* reviews/i',
            '[class*="review"] a:has-text("View all")',
            '[class*="review"] button:has-text("View all")',
        ]
        for sel in sels:
            try:
                loc = page.locator(sel).first
                if await loc.count() == 0:
                    continue
                await loc.scroll_into_view_if_needed(timeout=3_000)
                await loc.click(timeout=3_000)
                await self._wait_network_idle(page, timeout_ms=5_000)
                await self._wait_review_anchors(page)
                return True
            except Exception:
                continue
        return False

    async def _paginate_review_dom(self, page, block: dict, tab_count: int,
                                   target: int = 0) -> dict:

        if block is None:
            return block
        target = max(target or 0, tab_count or 0)
        reviews = block.get("reviews", []) or []
        seen = {_dom_review_key(r) for r in reviews}
        pages = block.get("pages_scraped") or 1
        stop = "reached max pages"
        for _ in self._review_pages(cap=40):
            clicked = False
            for sel in _REVIEW_NEXT_SELS:
                try:
                    loc = page.locator(sel).first
                    if await loc.count() == 0 or not await loc.is_enabled():
                        continue
                    await loc.scroll_into_view_if_needed(timeout=3_000)
                    await loc.click(timeout=3_000)
                    clicked = True
                    break
                except Exception:
                    continue
            if not clicked:
                stop = f"last review page ({pages})"
                break
            await self._wait_network_idle(page, timeout_ms=4_000)
            try:
                dom = await page.evaluate(scripts.REVIEWS_JS)
            except Exception as exc:
                stop = f"error: {exc.__class__.__name__}"
                break
            pages += 1
            added = 0
            for r in dom.get("reviews", []):
                if not _dom_review_has_content(r):
                    continue
                k = _dom_review_key(r)
                if k not in seen:
                    seen.add(k)
                    reviews.append(r)
                    added += 1
            if added == 0:
                stop = f"no new reviews on page {pages}"
                break
        block["reviews"] = reviews
        block["total_reviews"] = len(reviews)
        block["pages_scraped"] = pages
        block["stop_reason"] = stop
        return block

    @staticmethod
    def _merge_review_blocks(existing: dict | None, block: dict | None) -> dict | None:

        if existing is None:
            return block
        if block is None:
            return existing
        reviews = existing.get("reviews") or []
        existing["reviews"] = reviews
        seen = {_review_content_key(r) for r in reviews}
        for r in block.get("reviews") or []:
            k = _review_content_key(r)
            if k not in seen:
                seen.add(k)
                reviews.append(r)
        if block.get("native_items"):
            native = existing.get("native_items") or []
            nseen = {_item_key(it) for it in native}
            for it in block["native_items"]:
                kk = _item_key(it)
                if kk not in nseen:
                    nseen.add(kk)
                    native.append(it)
            existing["native_items"] = native
        existing["tab_count"] = max(existing.get("tab_count") or 0, block.get("tab_count") or 0)
        existing["total_reviews"] = max(len(reviews), existing.get("tab_count") or 0)
        labels = existing.get("tab_labels") or (
            [existing["tab_label"]] if existing.get("tab_label") else [])
        bl = block.get("tab_label")
        if bl and bl not in labels:
            labels.append(bl)
        if labels:
            existing["tab_labels"] = labels
        return existing

    async def _finalize_review_block(self, page, block: dict, feedback_cap, tab_count: int,
                                     target: int = 0) -> dict:
        if block is None:
            return block
        target = max(target or 0, tab_count or 0)
        if feedback_cap:
            full, pages, stop = await self._collect_all_feedback(page, feedback_cap, tab_count, target)
            if full:
                block["native_items"] = full
                block["reviews"] = [parsing.normalize_native_item(x) for x in full]
                block["total_reviews"] = max(target, len(full))
                block["_source"] = "api_paginated"
                block["pages_scraped"] = pages
                block["stop_reason"] = stop
                return block

        # "View all reviews" opens further review pages to reach everything.
        if tab_count and len(block.get("reviews", []) or []) < tab_count:
            if await self._open_full_reviews(page):
                try:
                    dom = await page.evaluate(scripts.REVIEWS_JS)
                    reviews = block.get("reviews", []) or []
                    seen = {_dom_review_key(r) for r in reviews}
                    for r in dom.get("reviews", []):
                        if _dom_review_has_content(r) and _dom_review_key(r) not in seen:
                            seen.add(_dom_review_key(r))
                            reviews.append(r)
                    block["reviews"] = reviews
                except Exception:
                    pass
        return await self._paginate_review_dom(page, block, tab_count, target)

    async def _feedback_route(self, route):
        try:
            req = route.request
            if req.resource_type in ("image", "media", "font"):
                await route.abort()
                return
            if _FEEDBACK_BLOCK_RE.search(req.url):
                await route.abort()
                return
            await route.continue_()
        except Exception:
            try:
                await route.continue_()
            except Exception:
                pass

    async def _next_is_disabled(self, nxt) -> bool:
        try:
            cls = (await nxt.get_attribute("class")) or ""
            aria = (await nxt.get_attribute("aria-disabled")) or ""
            return "disabled" in cls.lower() or aria == "true"
        except Exception:
            return False

    async def _dismiss_feedback_overlays(self, page) -> None:
        try:
            await page.evaluate("""
                () => {
                  const sels = ['#launcher','[id*="chat" i]','[class*="chat" i]',
                    '[class*="im-bar" i]','[class*="cookie" i]','[class*="consent" i]',
                    '[class*="gdpr" i]','[class*="contact-bar" i]','[class*="bottom-bar" i]',
                    '[class*="bottombar" i]','[class*="detail-fixed" i]','[class*="float-bar" i]'];
                  for (const s of sels) document.querySelectorAll(s).forEach(e => {
                    if (e.closest('.next-pagination')) return;
                    const st = getComputedStyle(e);
                    if (st.position === 'fixed' || st.position === 'sticky') e.style.display = 'none';
                  });
                }
            """)
        except Exception:
            pass

    async def _click_next_robust(self, page, nxt) -> bool:
        try:
            await nxt.scroll_into_view_if_needed(timeout=3_000)
        except Exception:
            pass
        await self._dismiss_feedback_overlays(page)
        for attempt in ("normal", "force", "js"):
            try:
                if attempt == "normal":
                    await nxt.click(timeout=5_000)
                elif attempt == "force":
                    await nxt.click(timeout=3_000, force=True)
                else:
                    await nxt.evaluate("el => el.click()")
                return True
            except Exception:
                continue
        return False

    async def _wait_feedback_change(self, page, prev_first_id, timeout_ms: int = 6_000) -> bool:
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout_ms / 1000
        while loop.time() < deadline:
            try:
                items = await page.evaluate(scripts.FEEDBACK_JS)
            except Exception:
                return False
            fid = _feedback_first_id(items)
            if fid and fid != prev_first_id:
                return True
            await asyncio.sleep(0.25)
        return False

    async def _fetch_store_feedback(self, ctx, feedback_url: str, tab_count: int) -> dict:
        page = await self._new_page(ctx)
        await page.route("**/*", self._feedback_route)
        collected: dict[tuple, dict] = {}
        termination = "page_cap"
        pages = 0
        try:
            await self._goto(page, feedback_url, timeout_ms=45_000)

            async def _await_template(timeout_ms: int) -> bool:
                try:
                    await page.wait_for_function(scripts.HAS_REVIEW_ITEM_JS, timeout=timeout_ms)
                    return True
                except Exception:
                    return False

            if not await _await_template(15_000):
                try:
                    await self._scroll_page(page)
                except Exception:
                    pass
                if not await _await_template(8_000):
                    try:
                        await page.reload(wait_until="domcontentloaded", timeout=45_000)
                        await self._wait_for_captcha_clear(page)
                        await self._scroll_page(page)
                    except _FATAL:
                        raise
                    except Exception:
                        pass
                    if not await _await_template(15_000):
                        _log.warning("event=feedback_no_template url=%s", feedback_url[:80])
                        return {"reviews": [], "complete": False,
                                "termination": "no_template", "pages": 0}

            no_new_streak = 0
            for _ in self._review_pages(cap=self.cfg.feedback_page_cap):
                pages += 1
                try:
                    items = await page.evaluate(scripts.FEEDBACK_JS)
                except Exception:
                    termination = "extract_error"
                    break
                first_id = _feedback_first_id(items)
                added = 0
                for r in items:
                    if r.get("reviewer", "N/A") == "N/A" and r.get("text", "N/A") == "N/A":
                        continue
                    k = _feedback_key(r)
                    if k not in collected:
                        collected[k] = r
                        added += 1
                if added == 0:
                    no_new_streak += 1
                    if no_new_streak >= 2:
                        termination = "no_new_reviews"
                        break
                else:
                    no_new_streak = 0

                nxt = page.locator('.next-pagination button.next-next, '
                                   '.next-pagination .next-next button, '
                                   '.next-pagination button:has-text("Next")').first
                try:
                    cnt = await nxt.count()
                    enabled = (cnt > 0) and await nxt.is_enabled() and not await self._next_is_disabled(nxt)
                except Exception:
                    cnt, enabled = 0, False
                if cnt == 0 or not enabled:
                    termination = "next_disabled"
                    break
                if not await self._click_next_robust(page, nxt):
                    termination = "click_failed"
                    break
                if not await self._wait_feedback_change(page, first_id, timeout_ms=8_000):
                    await self._click_next_robust(page, nxt)
                    if not await self._wait_feedback_change(page, first_id, timeout_ms=8_000):
                        termination = "stale_after_click"
                        break

            # A natural end (no next page, or no new reviews after retries) means
            # the store listed every feedback it exposes -- treat it as complete.
            complete = termination in parsing._NATURAL_END
            _log.info("event=feedback_extracted collected=%d pages=%d term=%s complete=%s",
                      len(collected), pages, termination, complete)
            return {"reviews": list(collected.values()), "complete": complete,
                    "termination": termination, "pages": pages}
        except _FATAL:
            raise
        except Exception as e:
            if _is_closed_error(e):
                raise BrowserClosedError("browser was closed") from e
            _log.warning("event=feedback_failed url=%s error=%s", feedback_url[:70], e)
            return {"reviews": list(collected.values()), "complete": False,
                    "termination": "error", "pages": pages}
        finally:
            try:
                await page.close()
            except Exception:
                pass

    async def _get_feedback(self, ctx, feedback_url: str, store_tab: int, company_id) -> dict:
        cid = company_id
        if cid is not None and cid in self._feedback_cache:
            return self._feedback_cache[cid]
        if cid is not None and cid in self._feedback_inflight:
            return await self._feedback_inflight[cid]

        host = urllib.parse.urlparse(feedback_url).hostname or feedback_url
        if host in self._blocked_hosts:
            raise BlockedError(f"alibaba: {host} already confirmed CAPTCHA-blocked this run")
        if self.hooks is not None and host not in self._cooldown_checked:
            self._cooldown_checked.add(host)
            try:
                if await self.hooks.host_recently_blocked("alibaba", host):
                    self._blocked_hosts.add(host)
                    raise BlockedError(
                        f"alibaba: {host} was blocked recently (cooling down) -- "
                        "skipping without a new request this run")
            except BlockedError:
                raise
            except Exception as exc:  # cooldown lookup is best-effort, never blocks scraping
                _log.warning("event=cooldown_check_failed host=%s error=%s", host, exc)

        fut = None
        if cid is not None:
            fut = asyncio.get_event_loop().create_future()
            # Mark a failure as retrieved even when no other product is waiting on it.
            fut.add_done_callback(lambda f: f.cancelled() or f.exception())
            self._feedback_inflight[cid] = fut
        try:
            async with self._feedback_sem:
                res = await self._fetch_store_feedback(ctx, feedback_url, store_tab)
            if cid is not None and res and res["reviews"] and res["termination"] not in (
                "error", "no_template", "click_failed", "stale_after_click", "extract_error"
            ):
                self._feedback_cache[cid] = res
            if fut is not None and not fut.done():
                fut.set_result(res)
            return res
        except Exception as e:
            if fut is not None and not fut.done():
                fut.set_exception(e)
            raise
        finally:
            if cid is not None:
                self._feedback_inflight.pop(cid, None)

    async def _extract_description(self, page) -> dict | None:

        try:
            module = page.locator('[data-module-name*="description" i]').first
            if await module.count() == 0:
                return None
            await module.scroll_into_view_if_needed(timeout=5_000)
            try:
                await page.wait_for_function(
                    """() => document.querySelector('[data-testid="product-detail-text-sort"]')
                             || document.querySelector('iframe[src*="descIframe" i]')""",
                    timeout=6_000)
            except Exception:
                pass
            raw = await page.evaluate(scripts.DESCRIPTION_JS)
            if raw.get("iframe_url"):
                raw["iframe_text"] = await self._iframe_text(page)
            return raw
        except Exception as e:
            if _is_closed_error(e) or page.is_closed():
                raise BrowserClosedError("browser was closed") from e
            _log.warning("event=description_extract_failed error=%s", e)
            return None

    @staticmethod
    async def _iframe_text(page, timeout_s: float = 6.0) -> str | None:
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout_s
        while loop.time() < deadline:
            frame = next((f for f in page.frames if "descIframe" in (f.url or "")), None)
            if frame is not None:
                try:
                    text = await frame.evaluate("document.body ? document.body.innerText : ''")
                    if text and text.strip():
                        return text
                except Exception:
                    pass
            await asyncio.sleep(0.4)
        return None

    async def _fetch_reviews(self, ctx, href: str,
                             precheck: Callable[[dict], bool] | None = None) -> dict:

        page = await self._new_page(ctx)
        api_captures: list[dict] = []

        async def _on_response(response):
            try:
                ct = response.headers.get("content-type", "")
                url = response.url
                hint = re.search(r"feedback|review|evaluat|comment|rate", url, re.I)
                if "json" not in ct and not hint:
                    return
                try:
                    body = await response.json()
                except Exception:
                    try:
                        txt = await response.text()
                        txt = re.sub(r"^[^{\[]*", "", txt).strip()
                        txt = re.sub(r"\)\s*;?\s*$", "", txt)
                        body = json.loads(txt)
                    except Exception:
                        return
                if not isinstance(body, dict):
                    return
                req = response.request
                try:
                    headers = await req.all_headers()
                except Exception:
                    headers = {}
                api_captures.append({
                    "url": response.url, "body": body, "method": req.method,
                    "headers": headers, "post_data": req.post_data,
                })
            except Exception:
                pass

        page.on("response", _on_response)
        result = {"date_posted": "N/A", "product_reviews": None, "store_reviews": None,
                  "seller": None, "store_review_summary": None, "product_media": None,
                  "product_ex": None, "product_review_summary": None, "product_description": None,
                  "product_coupon": None}
        try:
            # Pacing between detail pages comes from the shared _goto throttle.
            await self._goto(page, href, timeout_ms=45_000, settle_ms=4_000)

            try:
                sj = await page.evaluate(scripts.SELLER_JS)
                if sj:
                    result["seller"] = sj.get("seller")
                    result["store_review_summary"] = sj.get("store_review_summary")
                    result["product_media"] = sj.get("product_media")
                    result["product_ex"] = sj.get("product_ex")
                    result["product_review_summary"] = sj.get("product_review_summary")
                else:
                    _log.warning("event=detail_data_missing url=%s", href[:90])
                    await self._save_debug(page, f"detail_{product_id_from_href(href)}")
            except Exception as e:
                if _is_closed_error(e):
                    raise BrowserClosedError("browser was closed") from e
                _log.warning("event=seller_extract_failed error=%s", e)

            # Seller/price data is in hand: drop a product the request filters
            # reject before the (slow) review tabs and store-feedback crawl.
            if precheck is not None and result.get("seller") is not None and not precheck(result):
                result["rejected"] = True
                return result

            try:
                result["product_coupon"] = await page.evaluate(scripts.COUPON_JS)
            except Exception as e:
                if _is_closed_error(e):
                    raise BrowserClosedError("browser was closed") from e
                _log.warning("event=coupon_extract_failed error=%s", e)

            result["product_description"] = await self._extract_description(page)

            prs = result.get("product_review_summary") or {}
            prod_total = parsing.to_int(prs.get("total_review_count")) or 0

            tabs: list[tuple[str, int, object]] = []
            # Tabs sit near the top of the page layout in practice, so capping
            # how many elements each selector scans keeps the generic "div"
            # fallback from calling .inner_text() on every div on a dense page.
            _TAB_SCAN_LIMIT = 300
            _TAB_SCAN_ATTR = "data-wde-tab-scan"
            for sel in ('[role="tab"]', "li", "a", "button", "span", "div"):
                try:
                    # Bounded in JS before any Playwright handle/locator is
                    # created: page.locator(sel).all() would otherwise resolve
                    # *every* match (document.querySelectorAll(sel), e.g. every
                    # "div" on a dense page) into a handle before the Python-side
                    # slice applied. Here the broad query + slice + tag happens
                    # once in JS, and only the (at most _TAB_SCAN_LIMIT) tagged
                    # elements ever get a Locator afterward.
                    scanned = await page.evaluate(
                        """([sel, attr, limit]) => {
                            const nodes = Array.from(document.querySelectorAll(sel)).slice(0, limit);
                            nodes.forEach((el, i) => el.setAttribute(attr, String(i)));
                            return nodes.length;
                        }""",
                        [sel, _TAB_SCAN_ATTR, _TAB_SCAN_LIMIT],
                    )
                    for i in range(scanned):
                        loc = page.locator(f'[{_TAB_SCAN_ATTR}="{i}"]')
                        txt = (await loc.inner_text()).strip()
                        m = re.search(r"(.+?)\s*\((\d+)\)", txt)
                        if m and re.search(r"review|feedback|evaluate|store|product|supplier", m.group(1), re.I):
                            cnt = int(m.group(2))
                            if cnt > 0:
                                tabs.append((m.group(1).strip(), cnt, loc))
                except Exception:
                    pass
                if tabs:
                    # This tier's tags stay on the live elements: the `loc`
                    # objects just stored in `tabs`/`uniq` are selected by
                    # that attribute and are still used below (scroll/click)
                    # -- removing it now would make them resolve to nothing.
                    break
                # No tabs from this tier: safe to untag before trying the next
                # selector so a later tier's indices don't collide with these.
                try:
                    await page.evaluate(
                        "(attr) => document.querySelectorAll(`[${attr}]`).forEach(el => el.removeAttribute(attr))",
                        _TAB_SCAN_ATTR,
                    )
                except Exception:
                    pass

            if not tabs:
                await self._wait_review_anchors(page)
                block, date, fb = await self._extract_current_reviews(page, api_captures)
                block = await self._finalize_review_block(page, block, fb, 0, target=prod_total)
                result["date_posted"] = date
                if block:
                    block["tab_label"] = "default"
                    result["product_reviews"] = block
                return result

            uniq: dict[str, tuple[str, int, object]] = {}
            for label, cnt, loc in tabs:
                key = label.lower()
                if key not in uniq or cnt > uniq[key][1]:
                    uniq[key] = (label, cnt, loc)

            # Every label here already passed the keyword regex above, but
            # only as a substring of whatever text happened to precede the
            # "(count)" match -- a short, clean label is confidently a real
            # tab; a long one more likely means the regex grabbed an
            # unrelated text blob that happens to mention one of these
            # keywords somewhere. No labels this short is a signal Alibaba's
            # markup may have shifted under this heuristic -- not acted on
            # (the existing fallback behaviour is unchanged), just logged so
            # it's visible instead of silently scraping the wrong tab set.
            if not any(len(label) <= 40 for label in uniq):
                _log.warning("event=review_tabs_suspicious labels=%s", list(uniq.keys())[:10])

            for label, cnt, loc in uniq.values():
                rtype = _classify_review_tab(label)
                try:
                    api_captures.clear()
                    await loc.scroll_into_view_if_needed()
                    try:
                        async with page.expect_response(
                            re.compile(r"feedback|review|evaluat|comment|rate", re.I),
                            timeout=8_000):
                            await loc.click()
                    except Exception:
                        pass

                    await self._wait_network_idle(page, timeout_ms=8_000)
                    await self._wait_review_anchors(page)
                except Exception as e:
                    _log.warning("event=tab_click_failed label=%r error=%s", label, e)
                    continue

                tgt = max(cnt, prod_total) if rtype == "product_reviews" else cnt
                block, date, fb = await self._extract_current_reviews(page, api_captures)
                block = await self._finalize_review_block(page, block, fb, cnt, target=tgt)
                if date and date != "N/A":
                    result["date_posted"] = date
                if block:
                    block["tab_label"] = label
                    block["tab_count"] = cnt
                    if rtype == "product_reviews":
                        result[rtype] = self._merge_review_blocks(result[rtype], block)
                    else:
                        existing = result[rtype]
                        if existing is None or block["total_reviews"] > existing["total_reviews"]:
                            result[rtype] = block

            seller = result.get("seller") or {}
            fb_url = seller.get("feedbackUrl")
            cid = seller.get("companyId")
            store_bk = result.get("store_reviews")
            store_tab = (store_bk or {}).get("tab_count", 0) or 0
            if fb_url and (store_tab or store_bk):
                try:
                    fb_res = await self._get_feedback(ctx, fb_url, store_tab, cid)
                except BrowserClosedError:
                    # Genuinely fatal to the whole run -- not a per-seller,
                    # recoverable block.
                    raise
                except Exception as e:
                    # Includes BlockedError (the seller's own feedback
                    # subdomain CAPTCHA-blocked, or its cross-run cooldown):
                    # the challenge, if any, was already detected/notified
                    # inside _get_feedback's own call chain before this
                    # raised -- nothing to redo here. Everything already
                    # extracted from the PRODUCT's own detail page above
                    # (seller, store_review_summary, product_reviews, media,
                    # description, coupon) is still accurate and worth
                    # keeping; only the separate feedback-page augmentation
                    # (the full paginated store review text) is missing --
                    # losing that too, by re-raising and discarding this
                    # whole `result`, used to throw away a fully-scraped
                    # product over one blocked seller page.
                    _log.warning("event=feedback_augment_failed error=%s", e)
                    fb_res = None
                    if isinstance(e, BlockedError):
                        if store_bk is None:
                            store_bk = {"overall_rating": "N/A", "tab_count": store_tab,
                                        "tab_label": "Store reviews"}
                            result["store_reviews"] = store_bk
                        store_bk.setdefault("stop_reason", "store feedback page CAPTCHA-blocked this run")
                        store_bk.setdefault("feedback_complete", False)
                    result["store_feedback_blocked"] = isinstance(e, BlockedError)
                if fb_res and fb_res["reviews"]:
                    if store_bk is None:
                        store_bk = {"overall_rating": "N/A", "tab_count": store_tab,
                                    "tab_label": "Store reviews"}
                        result["store_reviews"] = store_bk
                    if len(fb_res["reviews"]) >= len(store_bk.get("reviews", []) or []):
                        store_bk["reviews"] = copy.deepcopy(fb_res["reviews"])
                        store_bk["total_reviews"] = len(fb_res["reviews"])
                        store_bk["_source"] = "feedback_page"
                        store_bk["feedback_complete"] = fb_res["complete"]
                        store_bk["feedback_termination"] = fb_res["termination"]
                        store_bk["feedback_pages"] = fb_res.get("pages")
                        store_bk["product_tab_count"] = store_tab

            return result
        except _FATAL:
            raise
        except Exception as e:
            if _is_closed_error(e) or self._closed:
                raise BrowserClosedError("browser was closed") from e
            _log.error("event=review_failed url=%s error=%s", href[:70], e)
            result["error"] = f"{e.__class__.__name__}: {str(e)[:280]}"
            return result
        finally:
            try:
                await page.close()
            except Exception:
                pass

    async def run(self) -> list[dict]:
        cfg = self.cfg
        all_models: list[dict] = []
        total = 0
        # Same safety bound as Amazon when "all pages" (0) is requested.
        page_limit = cfg.max_pages if cfg.max_pages > 0 else 50

        _log.info(
            "event=engine_start search=%r sort=%s max_pages=%s max_products=%s "
            "fetch_reviews=%s headless=%s channel=%s",
            cfg.search_text, cfg.sort_by, cfg.max_pages, cfg.max_products,
            cfg.fetch_reviews, cfg.headless, cfg.browser_channel,
        )

        async with async_playwright() as pw:
            launch_args = ["--disable-blink-features=AutomationControlled", "--start-maximized"]
            browser = None
            mode = "persistent_profile" if cfg.chrome_profile_dir else "fresh_context"
            _log.info(
                "event=browser_launching mode=%s channel=%s headless=%s profile=%s",
                mode, cfg.browser_channel, cfg.headless, cfg.chrome_profile_dir,
            )
            async def _do_launch():
                nonlocal browser
                if cfg.chrome_profile_dir:
                    Path(cfg.chrome_profile_dir).mkdir(parents=True, exist_ok=True)
                    return await pw.chromium.launch_persistent_context(
                        cfg.chrome_profile_dir, channel=cfg.browser_channel,
                        headless=cfg.headless, args=launch_args, proxy=proxy_settings(),
                        **self._context_options())
                # Ephemeral path: keep the browser handle so it can be closed
                # explicitly in the `finally` below.
                browser_ = await pw.chromium.launch(
                    headless=cfg.headless, channel=cfg.browser_channel, args=launch_args,
                    proxy=proxy_settings())
                browser = browser_
                return await self._new_context(browser_)

            try:
                ctx = await with_chrome_fallback(
                    _do_launch, platform="alibaba", pw=pw, profile_dir=cfg.chrome_profile_dir,
                    headless=cfg.headless, user_agent=random.choice(USER_AGENTS),
                    locale="en-US", proxy=proxy_settings(), viewport=random.choice(VIEWPORTS),
                    extra_args=launch_args,
                )
            except Exception as exc:
                _log.error(
                    "event=browser_launch_failed channel=%s headless=%s error=%s",
                    cfg.browser_channel, cfg.headless, exc,
                )
                raise
            _log.info("event=browser_launched mode=%s", mode)
            ctx.on("close", lambda *_: setattr(self, "_closed", True))

            await ctx.add_init_script("""
                Object.defineProperty(Navigator.prototype, 'webdriver',  { get: () => undefined, configurable: true, enumerable: true });
                Object.defineProperty(Navigator.prototype, 'plugins',    { get: () => [1,2,3,4,5], configurable: true, enumerable: true });
                Object.defineProperty(Navigator.prototype, 'languages',  { get: () => ['en-US','en'], configurable: true, enumerable: true });
                window.chrome = window.chrome || { runtime: {} };
            """)

            seen: set[str] = set()
            try:
                for page_num in range(1, page_limit + 1):
                    if self.aborted or (cfg.max_products > 0 and total >= cfg.max_products):
                        break
                    # A safe boundary between pages -- nothing for this page
                    # has opened yet. The orchestrator's own cancellation
                    # check only runs between whole job *attempts*, so without
                    # this, Cancel Job (and marking a CAPTCHA challenge
                    # failed/cancelled, which sets the same flag) would have
                    # no effect until this entire run finished on its own.
                    await raise_if_cancelled(cfg.job_id)
                    url = _build_search_url(cfg, page_num)
                    _log.info("event=page_start page=%d url=%s", page_num, url[:90])
                    models: list[dict] = []
                    cards_found = None
                    page = None
                    try:
                        page = await self._new_page(ctx)
                        if page_num == 1:
                            await self._goto(page, "https://www.alibaba.com", wait_until="load",
                                             timeout_ms=60_000, settle_ms=4_000)
                            await asyncio.sleep(random.uniform(0.8, 1.5))

                        await self._goto(page, url, settle_ms=8_000)
                        await self._wait_network_idle(page, timeout_ms=8_000)

                        try:
                            link_count = await page.evaluate("document.querySelectorAll('a[href]').length")
                            if link_count < 10:
                                await page.reload(wait_until="domcontentloaded", timeout=cfg.nav_timeout_ms)
                                await self._wait_network_idle(page, timeout_ms=8_000)
                                if await self._has_captcha(page):
                                    await self._wait_for_captcha_clear(page)
                        except _FATAL:
                            raise
                        except Exception:
                            pass

                        card_sels = (
                            '.m-gallery-product-item-v2,[class*="search-card-e-offer"],'
                            '[class*="J-offer-wrapper"],[data-content="product-item"],'
                            '[class*="offer-list-item"],[class*="organic-list-offer"],'
                            '[class*="AlbCard"],[class*="offer-wrapper"],[class*="card-info"],'
                            '[class*="product-card"],a[href*="/product-detail/"],a[href*="product_"]'
                        )
                        dumped = False
                        try:
                            await page.wait_for_selector(card_sels, timeout=60_000)
                        except Exception:
                            _log.warning("event=cards_not_found page=%d", page_num)
                            await self._save_debug(page, f"search_page{page_num}")
                            dumped = True

                        await self._scroll_page(page)
                        models, cards_found = await self._extract_page(page, seen)
                        self.pages_processed += 1
                        if not cards_found and not dumped:
                            # Containers matched but no card parsed (as Amazon:
                            # keep the page for layout diagnosis).
                            await self._save_debug(page, f"search_page{page_num}")

                        remaining = cfg.max_products - total if cfg.max_products > 0 else 0
                        if cfg.accept is not None and models:
                            models = await self._fill_quota(ctx, models, remaining)
                        else:
                            if cfg.max_products > 0 and models:
                                models = models[:remaining] if remaining > 0 else []
                            if cfg.fetch_reviews and models:
                                await self._fetch_reviews_for(ctx, models)
                    except _FATAL as exc:
                        self._abort(exc, f"search page {page_num}")
                    except JobCancelledError:
                        # Must reach run_job's own except (_JobCancelled,
                        # JobCancelledError) clause so the job is marked
                        # cancelled (not just aborted/failed) -- the bare
                        # except Exception below would otherwise catch this
                        # too and report it as an ordinary page error.
                        raise
                    except Exception as exc:
                        if _is_closed_error(exc) or self._closed:
                            self._abort(BrowserClosedError("browser was closed"), f"search page {page_num}")
                        else:
                            _log.error("event=page_error page=%d error=%s", page_num, exc)
                            self.aborted = self.aborted or f"search page {page_num}: {exc}"
                    finally:
                        if page is not None:
                            try:
                                await page.close()
                            except Exception:
                                pass

                    # Products already extracted are kept even if the run stops
                    # here (partial results, as Amazon).
                    all_models.extend(models)
                    total += len(models)
                    _log.info("event=page_done page=%d products=%d total=%d", page_num, len(models), total)

                    if self.aborted:
                        _log.warning("event=run_stopped_early products=%d reason=%s", total, self.aborted)
                        break
                    if not cards_found:
                        _log.warning("event=no_products page=%d stopping", page_num)
                        break
                    if page_num < page_limit and (cfg.max_products <= 0 or total < cfg.max_products):
                        await asyncio.sleep(random.uniform(2.5, 4.5))
            finally:
                try:
                    await ctx.close()
                except Exception:
                    pass
                if browser is not None:
                    try:
                        await browser.close()
                    except Exception:
                        pass
                _log.info("event=browser_closed")

        _log.info("event=engine_done products=%d failures=%d skipped=%s",
                  len(all_models), len(self.failures), self.skipped)
        return all_models

    def _apply_detail(self, m: dict, rv: dict) -> None:
        """Merge one detail-page result into the search-card model."""
        for key in ("product_reviews", "store_reviews"):  # coverage counts before any filter
            block = rv.get(key)
            if block:
                block["extracted_before_filter"] = len(block.get("reviews") or [])
        if self.cfg.verified_reviews_only:
            for key in ("product_reviews", "store_reviews"):
                block = rv.get(key)
                if block and block.get("reviews"):
                    block["reviews"] = [r for r in block["reviews"] if r.get("verified_purchase")]
        m["reviews"]["detailed_reviews"] = rv
        m["store_feedback_blocked"] = bool(rv.get("store_feedback_blocked"))
        m["seller_native"] = rv.get("seller")
        status = self._detail_verification(m["supplier_details"], rv.get("seller"))
        if status:
            m["supplier_details"]["verification_status"] = status
        m["store_review_summary"] = rv.get("store_review_summary")
        m["product_ex"] = rv.get("product_ex")
        if (m["product_ex"] is not None and not m["product_ex"].get("price_tiers")
                and not m["product_ex"].get("price_range_detail")):
            _log.warning("event=detail_price_missing product_id=%s price_keys=%s",
                         m["product_details"]["product_id"], m["product_ex"].get("price_keys"))
        m["product_review_summary_native"] = rv.get("product_review_summary")
        prs = rv.get("product_review_summary") or {}
        if prs.get("total_review_count") is None and prs.get("average_star") is None:
            _log.info("event=product_review_data_absent product_id=%s review_keys=%s product_review_keys=%s",
                      m["product_details"]["product_id"], prs.get("review_keys"), prs.get("product_review_keys"))
        pm = rv.get("product_media") or {}
        if pm.get("images"):
            m["product_details"]["media"]["images"] = pm["images"]
        if pm.get("videos"):
            m["product_details"]["media"]["videos"] = pm["videos"]
        detail_date = rv.get("date_posted", "N/A")
        if detail_date and detail_date != "N/A":
            m["product_details"]["date_posted"] = detail_date
        m["product_description"] = parsing.description_block(rv.get("product_description"))
        m["product_coupon"] = rv.get("product_coupon")
        m["review_summary"] = parsing.build_review_summary(
            rv, card_rating=m["reviews"]["product_reviews"].get("rating"),
            product_url=m["product_details"]["product_detail_url"],
            detail_status="failed" if rv.get("error") else None)
        s = m["review_summary"]
        store = s.get("store_reviews") or {}
        pid = m["product_details"]["product_id"]
        _log.info("event=reviews_done product_id=%s product_available=%s product_extracted=%s "
                  "store_available=%s store_extracted=%s", pid, s.get("reviews_available"),
                  s.get("reviews_extracted"), store.get("total_reviews"), store.get("reviews_extracted"))
        if s.get("complete") is False or store.get("coverage_complete") is False:
            self.reviews_incomplete += 1
            _log.warning("event=reviews_incomplete product_id=%s product=%s/%s store=%s/%s reason=%s",
                         pid, s.get("reviews_extracted"), s.get("reviews_available"),
                         store.get("reviews_extracted"), store.get("total_reviews"),
                         s.get("incomplete_reason") or store.get("incomplete_reason"))

    @staticmethod
    def _card_only_summary(m: dict) -> None:
        """Review summary for a product kept with search-card data only, so
        every product carries the same ``review_summary`` keys (as Amazon)."""
        m["review_summary"] = parsing.build_review_summary(
            None, card_rating=m["reviews"]["product_reviews"].get("rating"),
            product_url=m["product_details"]["product_detail_url"],
            detail_status=m.get("detail_status"))

    @staticmethod
    def _log_extracted(m: dict) -> None:
        pd, ex = m["product_details"], m.get("product_ex") or {}
        detailed = m["reviews"].get("detailed_reviews") or {}
        n_reviews = sum(len((detailed.get(k) or {}).get("reviews") or [])
                        for k in ("product_reviews", "store_reviews"))
        desc = m.get("product_description") or {}
        _log.info("event=product_extracted product_id=%s price=%s specs=%d images=%d highlights=%d "
                  "description=%s reviews=%d title=%r", pd["product_id"], pd.get("price_range"),
                  len(ex.get("specifications") or {}), len((pd.get("media") or {}).get("images") or []),
                  len(desc.get("highlights") or []), desc.get("source"), n_reviews,
                  (pd.get("product_name") or "")[:60])

    async def _fill_quota(self, ctx, candidates: list[dict], remaining: int) -> list[dict]:

        accept = self.cfg.accept
        kept: list[dict] = []
        queue = list(candidates)
        while queue and not self.aborted:
            need = (remaining - len(kept)) if remaining > 0 else len(queue)
            if need <= 0:
                break
            batch, queue = queue[:need], queue[need:]
            if self.cfg.fetch_reviews:
                await self._fetch_reviews_for(ctx, batch)
            for m in batch:
                if m.get("detail_status") == "skipped_completed":
                    # Already persisted by an earlier run (incremental resume):
                    # neither kept nor rejected here, since re-fetching it to
                    # evaluate filters is the cost resume exists to avoid. The
                    # discovery loop pulls another candidate to fill the slot.
                    continue
                if m.get("detail_status") == "rejected_by_filters":
                    self.rejected_by_filters += 1
                elif accept(m):
                    kept.append(m)
                    await self._emit(m)
                else:
                    self.rejected_by_filters += 1
                    _log.info("event=product_rejected product_id=%s detail_status=%s",
                              m["product_details"]["product_id"], m.get("detail_status"))
        _log.info("event=quota_fill kept=%d rejected_total=%d unvisited=%d",
                  len(kept), self.rejected_by_filters, len(queue))
        return kept

    async def _fetch_reviews_for(self, ctx, models: list[dict]) -> None:

        sem = asyncio.Semaphore(max(1, self.cfg.review_concurrency))

        async def _one(m, slot_idx: int):
            pid = m["product_details"]["product_id"]
            if await self._already_completed(pid):
                m["detail_status"] = "skipped_completed"
                return
            if slot_idx > 0:
                await asyncio.sleep(random.uniform(0.6, 1.2) * slot_idx)
            async with sem:
                if self.aborted:
                    m["detail_status"] = "skipped_run_stopped"
                    self._card_only_summary(m)
                    return
                detail_host = urllib.parse.urlparse(
                    m["product_details"]["product_detail_url"]).hostname
                if detail_host and detail_host in self._blocked_hosts:
                    # The shared product/search host (not a per-seller
                    # feedback subdomain -- that one isn't known until this
                    # product's own fetch reaches it) is already confirmed
                    # CAPTCHA-blocked this run -- don't even start a request
                    # for this one, it would just fail-fast the same way
                    # (see _wait_for_captcha_clear). A product whose own
                    # seller-feedback host was blocked, but whose shared
                    # detail host was not, still gets its own fair attempt
                    # here; _wait_for_captcha_clear's own per-host check
                    # catches that case once the fetch actually reaches it.
                    m["detail_status"] = "skipped_captcha_blocked"
                    self._card_only_summary(m)
                    return
                try:
                    await raise_if_cancelled(self.cfg.job_id)
                except JobCancelledError:
                    m["detail_status"] = "skipped_run_stopped"
                    self._card_only_summary(m)
                    raise
                accept = self.cfg.accept
                precheck = (lambda rv: accept(self._preview(m, rv))) if accept else None
                try:
                    rv = await self._fetch_reviews(ctx, m["product_details"]["product_detail_url"],
                                                   precheck=precheck)
                except Exception as exc:
                    # Only a truly global failure (the browser itself is gone)
                    # aborts the rest of the batch. A CAPTCHA/access-restriction
                    # hit while fetching THIS one product's reviews does not
                    # necessarily mean every other, independent product page
                    # is equally blocked -- unlike a block on the shared
                    # search-results page (which still aborts remaining search
                    # pages via the _FATAL catch further up, since those pages
                    # share the same query and almost certainly hit the same
                    # block), so it no longer sets the shared `self.aborted`
                    # flag here. Detection/challenge-record/job-status handling
                    # is unchanged -- only whether sibling products are skipped.
                    if isinstance(exc, BrowserClosedError) or _is_closed_error(exc):
                        self._abort(exc, f"product {pid}")
                    elif isinstance(exc, BlockedError):
                        _log.warning("event=product_blocked product_id=%s error=%s", pid, exc)
                    else:
                        _log.error("event=product_failed product_id=%s error=%s", pid, exc)
                    m["detail_status"] = "failed"
                    self._card_only_summary(m)
                    self.failures.append({"product_id": pid, "error": str(exc)[:300]})
                    return
                if rv.get("rejected"):
                    m["detail_status"] = "rejected_by_filters"
                    preview = self._preview(m, rv)
                    _log.info("event=product_rejected product_id=%s verification=%s country=%s "
                              "business_type=%r title=%r", pid,
                              preview["supplier_details"].get("verification_status"),
                              (rv.get("seller") or {}).get("companyRegisterCountry"),
                              (rv.get("seller") or {}).get("companyBusinessType"),
                              (m["product_details"].get("product_name") or "")[:60])
                    return
                self._apply_detail(m, rv)
                if rv.get("error"):
                    m["detail_status"] = "failed"
                    self.failures.append({"product_id": pid, "error": rv["error"]})
                else:
                    m["detail_status"] = "ok"
                self._log_extracted(m)
                await asyncio.sleep(random.uniform(1.0, 2.0))

        await asyncio.gather(*[_one(m, i) for i, m in enumerate(models)])

    async def _save_debug(self, page, name: str) -> None:

        if not self.cfg.debug_dir:
            return
        try:
            d = Path(self.cfg.debug_dir) / "alibaba"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{name}.html").write_text(await page.content(), encoding="utf-8")
            await page.screenshot(path=str(d / f"{name}.png"))
        except Exception:
            pass