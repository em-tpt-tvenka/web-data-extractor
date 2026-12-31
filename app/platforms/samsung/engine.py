from __future__ import annotations

import asyncio
import random
import re
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import quote_plus

from playwright.async_api import Page, async_playwright

from app.captcha.manager import CaptchaUnresolvedError, captcha_manager
from app.core.exceptions import JobCancelledError
from app.core.logging import get_logger
from app.orchestrator.cancellation import raise_if_cancelled
from app.platforms import access_challenge, common
from app.platforms.browser import proxy_settings, random_user_agent
from app.platforms.browser_launch import with_chrome_fallback
from app.platforms.samsung import parsing

_log = get_logger("samsung.engine")


class BlockedError(Exception):
    """Raised when Samsung shows a CAPTCHA/interstitial that manual-only
    resolution (challenge_resolution.resolve) could not clear. Never
    produced by, or routed through, any automated solving -- it only ever
    reports that a human needs to intervene (headed) or that the run cannot
    proceed (headless)."""

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_STEALTH = """
Object.defineProperty(Navigator.prototype, 'webdriver', { get: () => undefined, configurable: true, enumerable: true });
window.chrome = window.chrome || { runtime: {} };
"""
# Access-challenge detection is centralized in app.platforms.access_challenge.

# Samsung's own error page title ("error | Samsung India") when a /buy/ slug
# does not resolve to a real product (HTTP 404).
_ERROR_TITLE_RE = re.compile(r"^error\b", re.I)

# Categories whose discovered URL is already the directly-visitable PDP;
# appending /buy/ (which works for phones/laptops/tablets/watches) 404s for
# these instead.
_APPLIANCE_CATEGORIES = {"refrigerators", "washers-and-dryers", "tvs", "air-conditioners"}


@dataclass
class EngineConfig:
    search_text: str
    base_url: str = "https://www.samsung.com/in"
    category: str | None = None
    exclude_keywords: list[str] = field(default_factory=list)
    # Accepted for parity with every other platform's request schema, but not
    # read below: Samsung discovery is single-page-per-tier (aisearch is one
    # SPA call; the listing and each sitemap are one fetch each), so there's
    # no pagination parameter to drive with this. max_products bounds results.
    max_pages: int = 1
    max_products: int = 20
    fetch_reviews: bool = True
    # Start of the requested date window (None = collect all time). Lets
    # review pagination stop early once a confirmed newest-first page is
    # entirely older than this.
    review_window_start: date | None = None
    headless: bool = False
    browser_channel: str = "chrome"
    chrome_profile_dir: str | None = None
    nav_timeout_ms: int = 60_000
    bv_api_url: str | None = None
    bv_passkey: str | None = None
    debug_dir: str | None = None
    # Bounded concurrency for visiting other known sibling SKUs' own /buy/
    # pages (new tab per variant, same browser context) when a real URL for
    # that SKU is known - see SamsungEngine._build_variant_details.
    variant_detail_concurrency: int = 3
    # Hard ceiling on sibling-variant pages visited per product (the variant
    # equivalent of Bazaarvoice pagination's 60-page ceiling): an unusually
    # large colour/storage matrix must not multiply page loads per product
    # without bound. Siblings past the cap are reported as not_visited.
    max_sibling_variant_pages: int = 24
    # Bounded concurrency for Bazaarvoice review pages once the total review
    # count is known from page 0; unused when date-window early-stop applies
    # (see _bazaarvoice), which must stay sequential (newest-first order).
    bv_page_concurrency: int = 4
    # Concurrent products (new tab per product, same browser context). Default
    # sequential; not yet validated for block-rate impact at >1.
    product_concurrency: int = 1
    search_retries: int = 3            # retries of a failed/timed-out aisearch navigation
    search_retry_backoff: float = 3.0  # seconds, doubled per retry
    captcha_wait_seconds: int = 300    # headed-mode manual-solve wait ceiling
    # The orchestrator's job_id, so a CAPTCHA pause is attributable to a job
    # in app/captcha/'s operator-facing challenge list.
    job_id: str = ""
    # Opt-in, off-by-default resource blocking (image/font/media), same as
    # Amazon's. Should be safe since parsing._media() reads image URLs from
    # raw HTML/JSON rather than rendered pixels, but not yet live-validated
    # here - confirm the lazy reviews.json fetch still fires before enabling.
    block_heavy_resources: bool = False


class SamsungEngine:
    def __init__(self, cfg: EngineConfig) -> None:
        self.cfg = cfg
        self.pages_processed = 0
        self.hooks = None  # optional incremental-storage/resume hooks, see app.storage.incremental
        self.emit_filter = None  # adapter post-filter: products it would drop are not stored
        # Set the first time a CAPTCHA/interstitial is confirmed+handled this
        # run (see _check_blocked). _check_blocked is called at several
        # independent points (the search/aisearch stage, and once per
        # concurrently-scraped product candidate) -- once Samsung's anti-bot
        # flags this session, every one of those otherwise rediscovers the
        # same block and runs its own full detect-notify-handle cycle
        # independently. This flag makes every call after the first fail
        # fast instead.
        self._captcha_block_confirmed = False
        # Set when a CAPTCHA/interstitial is confirmed unresolvable this run
        # (see run()): products already scraped are still returned instead
        # of being discarded -- see the matching fix on AmazonEngine.
        self.blocked_reason: str | None = None
        # Serializes the detect-and-notify sequence in _check_blocked so
        # concurrently-scraped candidates can't all observe
        # _captcha_block_confirmed as False and each run their own full
        # handle_challenge() call before the first one has set it -- see the
        # identical fix/comment on AlibabaEngine._captcha_lock.
        self._captcha_lock = asyncio.Lock()

    async def _already_completed(self, product_id: str) -> bool:
        """Resume: a product an earlier run finished (recently) is not
        scraped again. Samsung's real product_id is only known after
        scraping the page (unlike Amazon/Flipkart, whose discovery cards
        already carry one), so this is checked against
        parsing.likely_product_id's best-effort prediction from the URL
        alone -- a wrong guess just means a done product doesn't get
        skipped (no worse than no resume at all), never an incorrect skip."""
        if self.hooks is None or product_id is None:
            return False
        try:
            done = await self.hooks.product_completed("samsung", product_id)
        except Exception as exc:
            _log.warning("event=resume_check_failed product_id=%s error=%s", product_id, exc)
            return False
        if done:
            _log.info("event=product_skipped_completed product_id=%s", product_id)
        return bool(done)

    async def _emit(self, model: dict) -> None:
        """Hand a finished product to incremental storage; never fails the run."""
        if self.hooks is None:
            return
        try:
            if self.emit_filter is not None and not self.emit_filter(model):
                return
            await self.hooks.product_scraped("samsung", model)
        except Exception as exc:
            _log.warning("event=incremental_store_failed product_id=%s error=%s",
                         model.get("product_id"), exc)

    async def run(self) -> list[dict]:
        cfg = self.cfg
        _log.info("event=engine_start search=%r category=%s max_products=%s headless=%s",
                  cfg.search_text, cfg.category, cfg.max_products, cfg.headless)

        if not parsing.is_brand_available_on_samsung(cfg.search_text):
            _log.info("event=brand_not_samsung query=%r result=empty", cfg.search_text)
            return []

        category = cfg.category or parsing.resolve_category(cfg.search_text)
        models: list[dict] = []
        launch_args = ["--disable-blink-features=AutomationControlled", "--start-maximized"]

        async with async_playwright() as pw:
            browser = None
            mode = "persistent_profile" if cfg.chrome_profile_dir else "fresh_context"
            _log.info("event=browser_launching mode=%s channel=%s headless=%s", mode, cfg.browser_channel, cfg.headless)

            async def _do_launch():
                if cfg.chrome_profile_dir:
                    return await pw.chromium.launch_persistent_context(
                        cfg.chrome_profile_dir, channel=cfg.browser_channel, headless=cfg.headless,
                        args=launch_args, user_agent=random_user_agent(UA), locale="en-IN",
                        viewport={"width": 1440, "height": 900}, proxy=proxy_settings())
                browser_ = await pw.chromium.launch(headless=cfg.headless, channel=cfg.browser_channel,
                                                   args=launch_args, proxy=proxy_settings())
                return await browser_.new_context(user_agent=random_user_agent(UA), locale="en-IN", viewport={"width": 1440, "height": 900})

            try:
                ctx = await with_chrome_fallback(
                    _do_launch, platform="samsung", pw=pw, profile_dir=cfg.chrome_profile_dir,
                    headless=cfg.headless, user_agent=random_user_agent(UA), locale="en-IN",
                    proxy=proxy_settings(), viewport={"width": 1440, "height": 900}, extra_args=launch_args,
                )
            except Exception as exc:
                _log.error("event=browser_launch_failed error=%s", exc)
                raise
            await ctx.add_init_script(_STEALTH)
            if cfg.block_heavy_resources:
                async def _block_heavy(route):
                    if route.request.resource_type in ("image", "font", "media"):
                        await route.abort()
                    else:
                        await route.continue_()
                await ctx.route("**/*", _block_heavy)
            _log.info("event=browser_launched mode=%s", mode)

            try:
                urls = await self._discover(ctx, category)
                _log.info("event=discovery_done urls=%d", len(urls))
                target_urls = urls[:cfg.max_products] if cfg.max_products > 0 else urls
                sem = asyncio.Semaphore(max(1, cfg.product_concurrency))
                blocked: list[BlockedError] = []

                async def _scrape_one(url: str) -> dict | None:
                    if blocked:
                        return None
                    if await self._already_completed(parsing.likely_product_id(url)):
                        return None
                    async with sem:
                        if blocked:
                            return None
                        # A safe boundary -- nothing for this product has
                        # opened yet. The orchestrator's own cancellation
                        # check only runs between whole job *attempts*, so
                        # without this, Cancel Job (and marking a CAPTCHA
                        # challenge failed/cancelled, which sets the same
                        # flag) would have no effect until every product
                        # finished on its own.
                        await raise_if_cancelled(self.cfg.job_id)
                        page = await ctx.new_page()
                        try:
                            model = await self._scrape_product(ctx, page, url)
                            if model and model.get("product_name"):
                                _log.info("event=product_done id=%s reviews=%d",
                                          model.get("product_id"), len(model.get("reviews", [])))
                                await self._emit(model)
                                return model
                        except BlockedError as exc:
                            _log.error("event=product_blocked url=%s error=%s", url[:90], exc)
                            blocked.append(exc)
                        except JobCancelledError:
                            raise
                        except Exception as exc:
                            _log.error("event=product_failed url=%s error=%s", url[:90], exc)
                        finally:
                            try:
                                await page.close()
                            except Exception:
                                pass
                            await asyncio.sleep(random.uniform(1.0, 2.0))
                        return None

                results = await asyncio.gather(*(_scrape_one(u) for u in target_urls))
                models.extend(m for m in results if m is not None)
                if blocked:
                    # Confirmed unresolvable (headless, nothing to hand off
                    # to): stop attempting more candidates, but keep whatever
                    # was already scraped rather than discarding it as a hard
                    # run failure -- the adapter surfaces this as a warning,
                    # and blocked/failed products are never marked
                    # resume-complete (gated in _emit/_already_completed).
                    self.blocked_reason = str(blocked[0])
                    _log.error("event=engine_blocked reason=%s products_done=%d targets=%d",
                               self.blocked_reason, len(models), len(target_urls))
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

        _log.info("event=engine_done products=%d", len(models))
        return models

    async def _discover(self, ctx, category: str | None) -> list[str]:
        cfg = self.cfg
        base = cfg.base_url.rstrip("/")
        excludes = [k.lower() for k in cfg.exclude_keywords if k]
        found: list[str] = []
        seen: set[str] = set()

        def add(url: str):
            # Search/sitemap surface deep variant URLs that redirect to the
            # series landing page; map each to its canonical non-redirecting
            # /buy/ PDP and de-duplicate on that.
            url = parsing.canonical_buy_url(url, base)
            low = url.lower()
            if url in seen:
                return
            if excludes and any(k in low for k in excludes):
                return
            seen.add(url)
            found.append(url)

        page = await ctx.new_page()
        try:
            search_url = f"{base}/aisearch/?searchvalue={quote_plus(cfg.search_text)}"
            _log.info("event=search url=%s", search_url[:110])
            # A single transient nav failure (timeout, QUIC error, ...) must not
            # fall straight through to the much weaker sitemap-ranking fallback
            # below (same retry pattern as Flipkart's search loader).
            backoff = cfg.search_retry_backoff
            for attempt in range(cfg.search_retries):
                try:
                    await page.goto(search_url, wait_until="domcontentloaded", timeout=cfg.nav_timeout_ms)
                    await self._settle(page, 2500)
                    await self._dismiss(page)
                    for _ in range(3):
                        await page.evaluate("window.scrollBy(0, 800)")
                        await page.wait_for_timeout(900)
                    html = await self._html(page)
                    self.pages_processed += 1
                    html = await self._check_blocked(page, html, "aisearch")
                    urls = parsing.search_result_urls(html, page.url, base)
                    for u in urls:
                        add(u)
                        if cfg.max_products > 0 and len(found) >= cfg.max_products:
                            break
                    break
                except BlockedError:
                    # A real block is not a transient nav failure - retrying
                    # would just hit it again, so propagate it instead of
                    # letting it look like a genuine empty result.
                    raise
                except Exception as exc:
                    _log.warning("event=search_failed attempt=%d/%d error=%s",
                                attempt + 1, cfg.search_retries, exc)
                    if attempt + 1 >= cfg.search_retries:
                        break
                    await asyncio.sleep(backoff)
                    backoff *= 2
            _log.info("event=search_urls count=%d", len(found))
        finally:
            try:
                await page.close()
            except Exception:
                pass

        if cfg.max_products <= 0 or len(found) < cfg.max_products:
            # /aisearch/ is a client-rendered SPA shell that reliably finds
            # nothing for categories it doesn't index well (e.g. appliances).
            # The category's "all-<category>" landing page is server-rendered
            # with real links already in the first response, so try it first.
            listing_url = parsing.category_listing_url(category, base)
            if listing_url:
                try:
                    resp = await ctx.request.get(listing_url, timeout=cfg.nav_timeout_ms)
                    if not resp.ok:
                        _log.warning("event=category_listing_bad_status url=%s status=%d",
                                     listing_url, resp.status)
                    else:
                        listing_html = await resp.text()
                        listing_urls = parsing.search_result_urls(listing_html, listing_url, base)
                        _log.info("event=category_listing url=%s found=%d", listing_url, len(listing_urls))
                        for u in listing_urls:
                            add(u)
                            if cfg.max_products > 0 and len(found) >= cfg.max_products:
                                break
                except Exception as exc:
                    _log.warning("event=category_listing_failed url=%s error=%s", listing_url, exc)

        if cfg.max_products <= 0 or len(found) < cfg.max_products:
            for sm in parsing.sitemaps_for_category(category, base):
                try:
                    resp = await ctx.request.get(sm, timeout=cfg.nav_timeout_ms)
                    if not resp.ok:
                        _log.warning("event=sitemap_bad_status url=%s status=%d", sm, resp.status)
                        continue
                    xml = await resp.text()
                    sitemap_urls = parsing.product_urls_from_sitemap(xml, base, category)
                    _log.info("event=sitemap url=%s found=%d", sm, len(sitemap_urls))
                    terms = [t for t in re.findall(r"[a-z0-9]+", cfg.search_text.lower()) if len(t) > 1]
                    ranked = sorted(
                        sitemap_urls,
                        key=lambda u: -sum(1 for t in terms if t in u.lower()))
                    for u in ranked:
                        add(u)
                        if cfg.max_products > 0 and len(found) >= cfg.max_products:
                            break
                except Exception as exc:
                    _log.warning("event=sitemap_failed url=%s error=%s", sm, exc)
                if cfg.max_products > 0 and len(found) >= cfg.max_products:
                    break
        return found

    async def _check_blocked(self, page: Page, html: str, where: str) -> str:
        """Detect a CAPTCHA/interstitial via the centralized classifier and,
        if found, attempt manual-only resolution (headed: wait for a human
        to clear it; headless: fail immediately -- never auto-solved).
        Returns the (possibly re-fetched, post-clearance) HTML to use.
        Raises BlockedError if resolution does not succeed, so a block can
        never be silently reported as "0 results found"."""
        if self._captcha_block_confirmed:
            # Already confirmed blocked once this run -- fail fast with no
            # extra DOM check or notification (see the field's comment in
            # __init__); every other checkpoint/product would just
            # rediscover the same block independently otherwise.
            raise BlockedError(f"samsung: session already confirmed CAPTCHA-blocked this run (at {where})")
        detection = await self._detect_challenge(page)
        if not detection.blocked:
            return html

        # Several `await`s sit between the _captcha_block_confirmed check
        # above and it actually being set below -- without serializing this
        # section, concurrently-scraped candidates that each hit a block at
        # nearly the same moment could all pass that check and each run their
        # own full handle_challenge() call (see AlibabaEngine._captcha_lock
        # for the observed incident this mirrors).
        async with self._captcha_lock:
            if self._captcha_block_confirmed:
                raise BlockedError(f"samsung: session already confirmed CAPTCHA-blocked this run (at {where})")
            detection = await self._detect_challenge(page)
            if not detection.blocked:
                return html

            async def _clear_check() -> bool:
                return not (await self._detect_challenge(page)).blocked

            try:
                await captcha_manager.handle_challenge(
                    platform="samsung", job_id=self.cfg.job_id, page_text=html, url=page.url,
                    headless=self.cfg.headless, wait_for_clear=_clear_check,
                    wait_seconds=self.cfg.captcha_wait_seconds,
                    # A headless worker has no visible browser to wait on this
                    # in -- notify_only still creates and notifies a real,
                    # resolvable challenge (Action Center/popup) instead of
                    # silently failing with nothing for the user to see or act
                    # on. Resolved out-of-band via samsung.login_flow, mirroring
                    # amazon.engine._ensure_signed_in.
                    notify_only=self.cfg.headless,
                )
            except CaptchaUnresolvedError as exc:
                self._captcha_block_confirmed = True
                raise BlockedError(f"samsung blocked at {where}: {exc}") from exc
        return await self._html(page)

    async def _detect_challenge(self, page: Page) -> access_challenge.DetectionResult:
        """Classify what the user actually SEES, never the raw HTML: ordinary
        Samsung PDPs (confirmed live: Galaxy A06 /buy/) embed an invisible
        reCAPTCHA widget for an on-page form (``con_recaptcha`` /
        ``grecaptcha.render``), so the raw-HTML substring "captcha" matched
        on every such page and reported a challenge no one could see. A real
        reCAPTCHA image challenge renders in an iframe whose text is not part
        of the page body, so a visible challenge iframe is checked too."""
        try:
            text = await page.inner_text("body", timeout=5000)
        except Exception:
            text = ""
        try:
            title = await page.title()
        except Exception:
            title = ""
        detection = access_challenge.classify_text(f"{title}\n{text}")
        if detection.blocked:
            return detection
        try:
            frames = page.locator(
                "iframe[src*='recaptcha'][src*='bframe'], iframe[src*='hcaptcha'][src*='challenge']")
            for i in range(await frames.count()):
                if await frames.nth(i).is_visible():
                    return access_challenge.DetectionResult(
                        access_challenge.AccessStatus.CAPTCHA, "visible captcha challenge frame")
        except Exception:
            pass
        return detection

    def _looks_failed(self, model: dict | None, status: int | None) -> bool:
        """True when a /buy/ navigation did not land on a real product page:
        a non-2xx status, or Samsung's own "error | Samsung India" error page
        (seen on slugs its URL router does not recognize)."""
        if status is not None and status >= 400:
            return True
        name = (model or {}).get("product_name") or ""
        return not name.strip() or bool(_ERROR_TITLE_RE.match(name.strip()))

    async def _scrape_product(self, ctx, page: Page, url: str) -> dict | None:
        cfg = self.cfg
        # Capture Bazaarvoice's own reviews.json request as the review widget
        # loads: that URL carries the passkey + ProductId, so reviews work
        # without any pre-configured passkey.
        bv_urls: list[str] = []

        def _on_req(r):
            u = r.url
            if "bazaarvoice" in u and "reviews.json" in u:
                bv_urls.append(u)

        page.on("request", _on_req)
        try:
            # The deep slug + /buy/ resolves for most phone/laptop/tablet/
            # watch lines, but 404s for some (e.g. Galaxy A-series marketing
            # slugs) and for appliance categories, where the discovered URL is
            # already the directly visitable PDP. Try the canonical /buy/ form
            # first, then that URL with /buy/ dropped, then shorter guesses -
            # validating each live rather than assuming the category's pattern.
            if (cfg.category or "").lower() in _APPLIANCE_CATEGORIES:
                candidates = ([parsing.overview_url(url), url]
                             + parsing.buy_url_fallback_candidates(url, cfg.base_url))
            else:
                candidates = ([url, parsing.overview_url(url)]
                             + parsing.buy_url_fallback_candidates(url, cfg.base_url))
            model = None
            for attempt, candidate in enumerate(candidates):
                # One bounded retry for a genuine transient failure (timeout,
                # network blip) on THIS candidate, distinct from "this
                # candidate doesn't resolve" (a clean response that then
                # fails _looks_failed below) -- a one-off hiccup on an
                # otherwise-correct URL must not burn it and fall through to
                # a wrong candidate.
                resp = None
                nav_error: Exception | None = None
                for nav_attempt in range(2):
                    try:
                        resp = await page.goto(candidate, wait_until="domcontentloaded", timeout=cfg.nav_timeout_ms)
                        nav_error = None
                        break
                    except Exception as exc:
                        nav_error = exc
                        if nav_attempt == 0:
                            await page.wait_for_timeout(1500)
                if nav_error is not None:
                    _log.warning("event=buy_url_nav_failed url=%s error=%s", candidate[:100], nav_error)
                    continue
                await self._settle(page, 2000)
                await self._dismiss(page)
                await self._expand(page)
                # Scroll further so the (lazy) reviews widget enters view and
                # fires its reviews.json request.
                for _ in range(10):
                    await page.evaluate("window.scrollBy(0, 1200)")
                    await page.wait_for_timeout(450)
                await self._settle(page, 1500)
                html = await self._html(page)
                html = await self._check_blocked(page, html, f"product page (candidate {attempt})")
                candidate_model = parsing.parse_product(html, page.url)
                status = resp.status if resp else None
                if not self._looks_failed(candidate_model, status):
                    model = candidate_model
                    if attempt > 0:
                        _log.info("event=buy_url_fallback_resolved original=%s resolved=%s attempt=%d",
                                  url[:90], candidate[:90], attempt)
                    break
                _log.warning("event=buy_url_candidate_failed url=%s status=%s title=%r attempt=%d/%d",
                            candidate[:100], status, (candidate_model or {}).get("product_name"),
                            attempt, len(candidates) - 1)
            if model is None:
                _log.error("event=all_buy_url_candidates_failed url=%s candidates_tried=%d",
                          url[:100], len(candidates))
                return None

            # The commercial '/buy/' page just scraped carries no full
            # specification table (confirmed live: only a short "Features"/
            # "Review" tab pair). The real spec table lives on the per-SKU
            # overview page (same URL with '/buy/' dropped) and/or, for lines
            # whose overview page is itself a visual/marketing page with no
            # spec table (confirmed on Galaxy S flagships), on a separate
            # family-level '/specs/' page that overview page links to.
            # Fetch both, re-parse with the richer specs merged in, and keep
            # that result; fall back to the '/buy/'-only model on any failure.
            resolved_url = page.url
            extra_spec_html: list[str] = []
            try:
                ov_url = parsing.overview_url(resolved_url)
                if ov_url == resolved_url:
                    # The candidate that just resolved IS already the overview
                    # page (true for every appliance category, since their
                    # winning candidate is overview_url(url) itself -- see
                    # the candidate ordering above) -- re-navigating to the
                    # identical URL and re-fetching would be a no-op fetch.
                    # The page/html already on hand from the successful
                    # candidate above is the richer-spec source itself.
                    ov_html = html
                else:
                    await page.goto(ov_url, wait_until="domcontentloaded", timeout=cfg.nav_timeout_ms)
                    await self._settle(page, 1500)
                    await self._dismiss(page)
                    await self._expand(page)
                    for _ in range(6):
                        await page.evaluate("window.scrollBy(0, 1200)")
                        await page.wait_for_timeout(350)
                    ov_html = await self._html(page)
                    extra_spec_html.append(ov_html)
                specs_url = parsing.find_specs_page_url(ov_html, page.url)
                if specs_url:
                    await page.goto(specs_url, wait_until="domcontentloaded", timeout=cfg.nav_timeout_ms)
                    await self._settle(page, 1500)
                    await self._expand(page)
                    extra_spec_html.append(await self._html(page))
            except Exception as exc:
                _log.warning("event=spec_pages_fetch_failed url=%s error=%s", resolved_url[:100], exc)
            if extra_spec_html:
                enriched = parsing.parse_product(html, resolved_url, extra_spec_html=extra_spec_html)
                if enriched.get("product_name"):
                    model = enriched

            if model.get("product_name") and cfg.fetch_reviews:
                jsonld = model.get("reviews") or []
                bv, summary = await self._bazaarvoice(
                    ctx,
                    product_id=model.get("bv_product_id") or model.get("product_id"),
                    captured_urls=list(bv_urls),
                    passkey=model.get("bv_passkey"),
                    api_url=model.get("bv_api_url"),
                )
                model["reviews"] = parsing.merge_reviews(jsonld, bv)
                if summary:
                    model["review_summary"] = summary
                    ratings = model.get("ratings") or {}
                    if summary.get("average_rating") is not None:
                        ratings["average_rating"] = summary["average_rating"]
                    if summary.get("total_reviews") is not None:
                        ratings["total_reviews"] = summary["total_reviews"]
                        ratings["total_ratings"] = summary.get("total_ratings") or summary["total_reviews"]
                    if summary.get("rating_breakdown"):
                        ratings["breakdown"] = summary["rating_breakdown"]
                    model["ratings"] = ratings

            if model.get("product_name"):
                try:
                    model["variant_details"] = await self._build_variant_details(ctx, model)
                except Exception as exc:
                    _log.warning("event=variant_details_failed url=%s error=%s", resolved_url[:100], exc)
                    model["variant_details"] = []
            # Internal BV handles are not part of the normalized output.
            for k in ("bv_passkey", "bv_api_url", "bv_product_id"):
                model.pop(k, None)
            return model
        finally:
            try:
                page.remove_listener("request", _on_req)
            except Exception:
                pass

    async def _bazaarvoice(self, ctx, product_id: str | None, captured_urls: list[str] | None = None,
                           passkey: str | None = None, api_url: str | None = None):
        """Fetch ALL Bazaarvoice reviews for a product, paginating by Offset, and
        return ``(reviews, review_summary)``.

        Base URL precedence: the passkey + ProductId read from the page's hidden
        inputs (most reliable), then a reviews.json URL the widget itself
        requested, then the configured bv_api_url + bv_passkey."""
        from urllib.parse import urlsplit, urlunsplit, parse_qs, urlencode
        cfg = self.cfg
        base = None
        pk = passkey or cfg.bv_passkey
        api = (api_url or cfg.bv_api_url or "https://api.bazaarvoice.com/data").rstrip("/")
        if pk and product_id:
            base = (f"{api}/reviews.json?apiversion=5.4&passkey={pk}"
                    f"&Filter=ProductId:{product_id}&Include=Products&Stats=Reviews")
        elif captured_urls:
            base = captured_urls[-1]
        if not base:
            _log.info("event=bazaarvoice_skip id=%s reason=no_passkey_or_captured_url", product_id)
            return [], None
        sp = urlsplit(base)
        q = {k: v[0] for k, v in parse_qs(sp.query).items()}
        q.setdefault("apiversion", "5.4")
        q.setdefault("Include", "Products")
        q.setdefault("Stats", "Reviews")
        q["Limit"] = "100"
        q.setdefault("Sort", "SubmissionTime:desc")
        # Early-stop by date is only valid when this request is CONFIRMED sorted
        # newest-first -- a captured widget URL may carry its own different
        # Sort value, so check the value actually in effect, never assume it.
        date_sorted = q.get("Sort", "").strip().lower() == "submissiontime:desc"
        out: list[dict] = []
        summary = None
        total, pages = None, 0
        stop_reason = None
        # Each BV page holds up to 100 reviews; always collect everything
        # (hard safety ceiling of 60 pages = 6000 reviews).
        max_pages = 60

        def _page_url(offset: int) -> str:
            qq = dict(q)
            qq["Offset"] = str(offset)
            return urlunsplit((sp.scheme, sp.netloc, sp.path, urlencode(qq, safe=":,"), ""))

        async def _fetch(offset: int) -> dict | None:
            try:
                resp = await ctx.request.get(_page_url(offset), timeout=cfg.nav_timeout_ms)
                if not resp.ok:
                    _log.warning("event=bazaarvoice_http id=%s offset=%d status=%s", product_id, offset, resp.status)
                    return None
                return await resp.json()
            except Exception as exc:
                _log.warning("event=bazaarvoice_failed id=%s offset=%d error=%s", product_id, offset, exc)
                return None

        # Page 0 always fetched first and alone: it is what tells us the
        # real total, needed either way (to size the concurrent fetch below,
        # or simply to know when sequential pagination is done).
        data = await _fetch(0)
        if data is None:
            _log.info("event=bazaarvoice_done id=%s collected=0 total=None pages=0 stop=first_page_failed",
                      product_id)
            return out, summary
        summary = parsing.bazaarvoice_summary(data)
        batch = parsing.parse_bazaarvoice(data, product_id)
        out.extend(batch)
        total = data.get("TotalResults") if isinstance(data, dict) else None
        got = len(data.get("Results") or []) if isinstance(data, dict) else 0
        pages = 1
        date_window_active = date_sorted and cfg.review_window_start is not None
        if date_window_active and batch:
            batch_dates = [date.fromisoformat(r["posted_date"]) for r in batch if r.get("posted_date")]
            if batch_dates and all(d < cfg.review_window_start for d in batch_dates):
                stop_reason = "reached date window (newest-first)"

        if got == 0 or (total is not None and len(out) >= total) or stop_reason:
            pass  # nothing more to fetch
        elif date_window_active:
            # Early-stop-by-date depends on reading pages in strictly
            # newest-first order -- must stay sequential (unchanged from the
            # original implementation, just continuing from page 1 onward).
            offset = 100
            while pages < max_pages:
                data = await _fetch(offset)
                if data is None:
                    break
                batch = parsing.parse_bazaarvoice(data, product_id)
                out.extend(batch)
                if isinstance(data, dict):
                    total = data.get("TotalResults")
                    got = len(data.get("Results") or [])
                else:
                    got = 0
                pages += 1
                if got == 0 or (total is not None and len(out) >= total):
                    break
                if batch:
                    batch_dates = [date.fromisoformat(r["posted_date"]) for r in batch if r.get("posted_date")]
                    if batch_dates and all(d < cfg.review_window_start for d in batch_dates):
                        stop_reason = "reached date window (newest-first)"
                        break
                offset += 100
        else:
            # No date-window early-stop in play: the remaining page count is
            # now known (or safety-ceiling-bounded if the total was somehow
            # unreadable), so fetch them concurrently instead of one at a
            # time -- order no longer matters since nothing here depends on
            # reading pages newest-first.
            if total is not None:
                remaining_needed = max(0, total - len(out))
                remaining_pages = min(-(-remaining_needed // 100), max_pages - pages)
            else:
                remaining_pages = max_pages - pages
            if remaining_pages > 0:
                sem = asyncio.Semaphore(max(1, cfg.bv_page_concurrency))

                async def _fetch_bounded(offset: int) -> dict | None:
                    async with sem:
                        return await _fetch(offset)

                offsets = [100 * (i + 1) for i in range(remaining_pages)]
                results = await asyncio.gather(*(_fetch_bounded(o) for o in offsets))
                for data in results:
                    if data is None:
                        continue
                    batch = parsing.parse_bazaarvoice(data, product_id)
                    out.extend(batch)
                    pages += 1
                if total is not None and len(out) > total:
                    # A concurrent fetch can overshoot the known total by one
                    # page's worth if TotalResults shifted between page 0 and
                    # these requests (new reviews posted mid-fetch) -- trim to
                    # the reported total rather than report more than exists.
                    out = out[:total]
        _log.info("event=bazaarvoice_done id=%s collected=%d total=%s pages=%d stop=%s",
                  product_id, len(out), total, pages, stop_reason or "natural_end")
        return out, summary

    def _variant_attrs(self, option: dict) -> dict:
        return {k: v for k, v in (
            ("Colour", option.get("color")), ("Storage", option.get("storage")),
            ("RAM", option.get("memory")),
        ) if v}

    async def _build_variant_details(self, ctx, model: dict) -> list[dict]:
        """``variant_details`` for this discovered SKU's own record: its own
        (already-scraped) entry plus one entry per OTHER known sibling SKU in
        the same colour/storage family.

        Samsung's variant family is read from either the ld+json
        ``ProductGroup`` (which carries each sibling's own real page URL) or,
        when that is absent (confirmed live on Galaxy A-series), from the
        hidden ``BV-buyingOptionData`` map (colour/storage/SKU only, no URL --
        see ``parsing._variants_from_buying_option_data``). A sibling with a
        real URL is independently visited (new tab, same browser context,
        bounded concurrency, isolated failure) exactly like the current page
        was; a sibling with no URL is honestly reported as ``not_visited``
        with its known colour/storage/SKU, never a fabricated price."""
        variants = model.get("variants") or {}
        opts = [o for lst in variants.values() if isinstance(lst, list) for o in lst]
        if not opts:
            return []
        parent_id = model.get("product_id")
        current_opt, others = parsing.split_variant_options(variants, model.get("sku"))
        details: list[dict] = []
        if current_opt is not None:
            attrs = self._variant_attrs(current_opt)
            ratings = model.get("ratings") or {}
            current_sku = current_opt.get("product_id") or model.get("sku") or parent_id
            details.append({
                "variant_id": common.variant_id(parent_id, current_sku),
                "parent_product_id": parent_id,
                "platform_variant_id": current_sku,
                "variant_name": current_opt.get("option")
                or ", ".join(f"{k}: {v}" for k, v in attrs.items()) or parent_id,
                "attributes": attrs,
                "product_url": model.get("url"),
                "images": model.get("images", []),
                "videos": model.get("videos", []),
                "specifications": model.get("specifications", {}),
                "availability": (model.get("price") or {}).get("availability"),
                "commercial": {
                    "price": model.get("price") or {},
                    "offers": model.get("offers") or {},
                    "delivery": model.get("delivery") or {},
                },
                "metrics": {
                    "rating": ratings.get("average_rating"),
                    "total_ratings": ratings.get("total_ratings"),
                    "total_reviews": ratings.get("total_reviews"),
                },
                "variant_extraction": {
                    "status": "completed", "source": "platform",
                    "note": "current/selected SKU for this discovered URL - already scraped above",
                },
            })
        if not others:
            return details
        sem = asyncio.Semaphore(max(1, self.cfg.variant_detail_concurrency))

        parent_url = model.get("url")
        cap = max(0, self.cfg.max_sibling_variant_pages)
        budget_left = cap
        over_cap: set[int] = set()
        for i, o in enumerate(others):
            if parsing.sibling_variant_url(o.get("url"), o.get("product_id"), parent_url, self.cfg.base_url):
                if budget_left > 0:
                    budget_left -= 1
                else:
                    over_cap.add(i)
        if over_cap:
            _log.warning("event=sibling_variant_cap_reached parent=%s cap=%d skipped=%d",
                         parent_id, cap, len(over_cap))

        async def _one(i: int, option: dict) -> dict:
            if i in over_cap:
                return self._sibling_not_visited(
                    parent_id, option,
                    f"per-product sibling-variant page cap ({cap}) reached; not visited to bound "
                    "page loads -- its price and availability are therefore not reported")
            async with sem:
                page = await ctx.new_page()
                try:
                    return await self._scrape_sibling_variant(page, parent_id, parent_url, option)
                finally:
                    try:
                        await page.close()
                    except Exception:
                        pass

        results = await asyncio.gather(*[_one(i, o) for i, o in enumerate(others)])
        details.extend(results)
        return details

    def _sibling_base(self, parent_id: str | None, option: dict) -> dict:
        sku = option.get("product_id")
        attrs = self._variant_attrs(option)
        return {
            "variant_id": common.variant_id(parent_id, sku),
            "parent_product_id": parent_id,
            "platform_variant_id": sku,
            "variant_name": option.get("option") or ", ".join(f"{k}: {v}" for k, v in attrs.items()) or sku,
            "attributes": attrs,
            "product_url": option.get("url"),
        }

    def _sibling_not_visited(self, parent_id: str | None, option: dict, reason: str) -> dict:
        base = self._sibling_base(parent_id, option)
        base["variant_extraction"] = {"status": "not_visited", "source": "platform", "reason": reason}
        return base

    async def _scrape_sibling_variant(self, page: Page, parent_id: str | None, parent_url: str | None,
                                      option: dict) -> dict:
        """One OTHER sibling SKU's own ``variant_details`` entry: independently
        visited and parsed when a real, confirmed-working URL can be derived
        (see ``parsing.sibling_variant_url``), else honestly marked
        ``not_visited`` -- never a guessed/fabricated price."""
        cfg = self.cfg
        sku = option.get("product_id")
        url = parsing.sibling_variant_url(option.get("url"), sku, parent_url, cfg.base_url)
        if not url:
            return self._sibling_not_visited(
                parent_id, option,
                "no independently-visitable URL could be confirmed for this SKU from the "
                "source data (BV-buyingOptionData carries colour/storage/SKU but no page URL, "
                "and guessing a marketing-slug URL from the SKU alone is unreliable); its "
                "price and availability are therefore not reported rather than guessed")
        base = self._sibling_base(parent_id, option)
        base["product_url"] = url
        try:
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=cfg.nav_timeout_ms)
            await self._settle(page, 1500)
            await self._dismiss(page)
            await self._expand(page)
            for _ in range(8):
                await page.evaluate("window.scrollBy(0, 1200)")
                await page.wait_for_timeout(350)
            await self._settle(page, 800)
            html = await self._html(page)
            status = resp.status if resp else None
            parsed = parsing.parse_product(html, page.url)
            if self._looks_failed(parsed, status):
                raise ValueError(f"sibling buy page did not resolve to a real product (status={status})")
            price = parsed.get("price") or {}
            ratings = parsed.get("ratings") or {}
            base.update({
                "images": parsed.get("images", []),
                "videos": parsed.get("videos", []),
                "specifications": parsed.get("specifications", {}),
                "availability": price.get("availability"),
                "commercial": {
                    "price": price,
                    "offers": parsed.get("offers") or {},
                    "delivery": {"free_delivery": True} if (parsed.get("offers") or {}).get("free_delivery") else {},
                },
                "metrics": {
                    "rating": ratings.get("average_rating"),
                    "total_reviews": ratings.get("total_reviews"),
                },
                "variant_extraction": {
                    "status": "completed", "source": "platform",
                    "note": ("fetched from its own /buy/ page only - the overview/family-specs pages are "
                             "not re-fetched per sibling, to bound execution time, so its specifications "
                             "may be less complete than the parent SKU's own"),
                },
            })
        except Exception as exc:
            _log.warning("event=sibling_variant_failed parent=%s sku=%s url=%s error=%s",
                        parent_id, sku, url[:90], exc)
            base["variant_extraction"] = {"status": "failed", "source": "platform", "error": str(exc)[:200]}
        return base

    async def _expand(self, page: Page) -> None:
        for sel in (
            "button:has-text('Expand all')",
            ".pdd32-product-spec__expand-cta button",
            "button:has-text('See all specifications')",
            "button:has-text('View more')",
        ):
            try:
                btn = page.locator(sel).first
                if await btn.count() and await btn.is_visible():
                    await btn.click(timeout=1500)
                    await page.wait_for_timeout(500)
            except Exception:
                pass

    async def _dismiss(self, page: Page) -> None:
        for sel in ("#truste-consent-button", "button:has-text('Accept All')", "button[aria-label='Close']"):
            try:
                btn = page.locator(sel).first
                if await btn.count() and await btn.is_visible():
                    await btn.click(timeout=1500)
                    await page.wait_for_timeout(300)
                    return
            except Exception:
                pass
        try:
            await page.keyboard.press("Escape")
        except Exception:
            pass

    async def _html(self, page: Page) -> str:
        try:
            return await page.content()
        except Exception:
            return ""

    async def _settle(self, page: Page, timeout_ms: int) -> None:
        """SAM-perf3: condition-based replacement for a blind
        wait_for_timeout(timeout_ms) after a navigation/scroll settles the
        page (e.g. letting a lazily-triggered reviews.json fetch complete).
        Exits as soon as network activity goes idle, capped at the same
        timeout_ms the blind wait used -- so the worst case (no early exit)
        is identical to before; it only ever waits the same or less."""
        try:
            await page.wait_for_load_state("networkidle", timeout=timeout_ms)
        except Exception:
            pass
