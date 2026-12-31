from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field
from datetime import datetime, timezone

from playwright.async_api import Page, async_playwright

from app.captcha.manager import CaptchaUnresolvedError, captcha_manager
from app.core.logging import get_logger
from app.platforms import access_challenge, net_routing
from app.platforms.bestbuy import parsing
from app.platforms.browser import random_user_agent
from app.platforms.perf import RunStats

_log = get_logger("bestbuy.engine")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_STEALTH = """
Object.defineProperty(Navigator.prototype, 'webdriver', { get: () => undefined, configurable: true, enumerable: true });
window.chrome = window.chrome || { runtime: {} };
"""
# Access-challenge detection is centralized in app.platforms.access_challenge;
# "verify you are" (without "human") is a Best Buy-specific looser phrasing.
_EXTRA_CAPTCHA_TEXT = ("verify you are",)

_JS_LINKS = r"""
(maxProducts) => {
  const anchors = Array.from(document.querySelectorAll(
    'a[href*=".p"], a[href*="/product/"], a[href*="/site/"], a[href*="skuId="]'
  ));
  const seen = new Set(); const out = [];
  // Mirrors parsing.product_id_from_url: legacy numeric SKUs, current
  // alphanumeric /product/.../ SKUs, or a skuId= query param, in that order.
  const extractSku = (href) => {
    let m = href.match(/(\d{5,})\.p(?:[/?#]|$)/);
    if (m) return m[1];
    m = href.match(/\/product\/[^?#]*\/([A-Za-z0-9]{6,12})(?:[/?#]|$)/i);
    if (m && /\d/.test(m[1])) return m[1].toUpperCase();
    m = href.match(/skuId=([A-Za-z0-9]{5,12})/i);
    if (m) return m[1].toUpperCase();
    // Last resort: a bare 5+ digit run, but only as a whole token (word
    // boundary both sides) so digits embedded in category/campaign ids like
    // "abcat0010000.c" or "pcmcat1774297472214.c" aren't mistaken for SKUs.
    m = href.match(/\b(\d{5,})\b/);
    return m ? m[1] : null;
  };
  // a[href*="/site/"] also matches header/footer nav chrome (help center,
  // account, store locator, etc.) -- previously excluded only as a side
  // effect of extractSku's regex not happening to match those paths' ids.
  // Made explicit here so a future URL-scheme change can't silently let
  // nav-chrome noise back in.
  const NAV_CHROME_RE = /\/site\/(help-center|customer-service|account|my-best-buy|store-locator|gift-cards|order-status|promotions|financing|about-us|careers|investors)(?:[/?#]|$)/i;
  for (const a of anchors) {
    const href = a.href || "";
    if (NAV_CHROME_RE.test(href)) continue;
    const sku = extractSku(href);
    if (sku && !seen.has(sku)) { seen.add(sku); out.push(href); if (out.length >= maxProducts) break; }
  }
  return out;
}
"""
_JS_DOM = r"""
() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const titleEl = document.querySelector('h1.heading-5, h1[class*="heading"], h1');
  const priceEl = document.querySelector('.priceView-hero-price span[aria-hidden="true"], [class*="priceView-customer-price"]');
  const regEl = document.querySelector('[class*="pricing-price__regular-price"], .pricing-price__regular-price, [aria-label*="regular price" i]');
  const brandEl = document.querySelector('a[href*="/site/brands/"], [class*="brand"] a');
  const descEl = document.querySelector('[class*="product-description"], [data-testid*="description"], #product-description');
  const availEl = document.querySelector('[class*="fulfillment-add-to-cart-button"] button, [data-button-state]');
  // bbystatic.com encodes image size as ";maxHeight=N;maxWidth=N" before the
  // "?" query string, so the same image can appear at several sizes on one
  // page. Dedupe on the URL with size+query stripped, keeping the largest
  // observed maxWidth.
  const seenImg = new Map();
  document.querySelectorAll('img[src*="bbystatic.com"], img[src*="bestbuy.com"]').forEach(img => {
    let src = img.src || img.currentSrc || img.getAttribute('data-src');
    if (src && !src.includes('icon') && !src.includes('logo') && !src.includes('svg')) {
      const noQuery = src.split('?')[0];
      const m = noQuery.match(/;maxHeight=(\d+);maxWidth=(\d+)/i);
      const key = noQuery.replace(/;maxHeight=\d+;maxWidth=\d+/i, '');
      const width = m ? parseInt(m[2], 10) : 0;
      const cur = seenImg.get(key);
      if (!cur || width > cur.width) seenImg.set(key, {url: src, width});
    }
  });
  const images = Array.from(seenImg.values()).map(v => v.url);
  const videos = [];
  document.querySelectorAll('video source, video').forEach(v => {
    const s = v.src || v.currentSrc; if (s && s.startsWith('http') && !videos.includes(s)) videos.push(s);
  });
  // Rating fallback: Best Buy's rating widget renders a visually-hidden
  // string like "Rating 4.7 out of 5 stars with 35 reviews" (or "Not Yet
  // Reviewed"), which is plain text and more reliable than a computed
  // star-width style.
  let ratingValue = null, reviewCount = null;
  const hiddenRating = Array.from(document.querySelectorAll('.visually-hidden, [class*="visually-hidden"]'))
    .map(e => clean(e.innerText)).find(t => /rating[^.]*out of 5 stars/i.test(t) || /not yet reviewed/i.test(t));
  if (hiddenRating) {
    const rm = hiddenRating.match(/([\d.]+)\s*out of 5 stars(?:\s*with\s*([\d,]+)\s*reviews?)?/i);
    if (rm) {
      ratingValue = parseFloat(rm[1]);
      if (rm[2]) reviewCount = parseInt(rm[2].replace(/,/g, ''), 10);
    } else if (/not yet reviewed/i.test(hiddenRating)) {
      reviewCount = 0;
    }
  }
  if (reviewCount === null) {
    const reviewsEl = document.querySelector('.c-reviews, [class*="c-reviews"]');
    if (reviewsEl) {
      const cm = clean(reviewsEl.innerText).match(/([\d,]+)/);
      if (cm) reviewCount = parseInt(cm[1].replace(/,/g, ''), 10);
    }
  }
  return {
    title: clean(titleEl && titleEl.innerText),
    priceText: clean(priceEl && priceEl.innerText),
    regularPriceText: clean(regEl && regEl.innerText),
    brand: clean(brandEl && brandEl.innerText),
    description: clean(descEl && descEl.innerText),
    availabilityText: clean(availEl && availEl.innerText),
    ratingValue, reviewCount,
    images, videos
  };
}
"""

_JS_SPECS = r"""
() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const out = {};
  const add = (k, v) => { k = clean(k); v = clean(v); if (k && v && k.length <= 80 && v.length <= 300 && !(k in out)) out[k] = v; };
  document.querySelectorAll(
    '.spec-row, [class*="spec-row"], li.spec, ul.specs li, .specifications-list li, [data-testid*="spec"] li'
  ).forEach(row => {
    const k = (row.querySelector('.row-title, [class*="title"], dt, .spec-label, th'));
    const v = (row.querySelector('.row-value, [class*="value"], dd, .spec-value, td'));
    if (k && v) add(k.innerText, v.innerText);
  });
  document.querySelectorAll('table tr').forEach(tr => {
    const cells = [...tr.querySelectorAll('th,td')].map(c => clean(c.innerText)).filter(Boolean);
    if (cells.length >= 2) add(cells[0], cells.slice(1).join(' '));
  });
  document.querySelectorAll('dl').forEach(dl => {
    const dts = dl.querySelectorAll('dt'), dds = dl.querySelectorAll('dd');
    for (let i = 0; i < Math.min(dts.length, dds.length); i++) add(dts[i].innerText, dds[i].innerText);
  });
  return out;
}
"""

_JS_REVIEWS = r"""
() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const out = [];
  const nodes = document.querySelectorAll(
    'li.review-item, [class*="review-item"], .ugc-review, [data-testid*="review"] li, [itemprop="review"]'
  );
  nodes.forEach(n => {
    const whole = clean(n.innerText);
    if (whole.length < 15) return;
    let rating = null;
    const rm = whole.match(/([0-5](?:\.\d)?)\s*out of 5/i);
    if (rm) rating = parseFloat(rm[1]);
    const titleEl = n.querySelector('[class*="review-title"], h4, h3, [itemprop="name"]');
    const bodyEl = n.querySelector('[class*="ugc-review-body"], [class*="review-content"], [itemprop="reviewBody"], p');
    const authorEl = n.querySelector('[class*="reviewer-name"], [class*="ugc-author"], [itemprop="author"]');
    const dateEl = n.querySelector('time, [class*="submission"], [itemprop="datePublished"]');
    out.push({
      rating: rating,
      title: clean(titleEl && titleEl.innerText),
      text: clean(bodyEl && bodyEl.innerText),
      reviewer: clean(authorEl && authorEl.innerText),
      date: clean(dateEl && (dateEl.getAttribute('datetime') || dateEl.innerText)),
      verified: /verified purchase/i.test(whole)
    });
  });
  return out;
}
"""

# Count of review-ish nodes currently rendered, so _load_all_reviews can tell
# whether a "Show More Reviews" click actually added anything.
_JS_REVIEW_COUNT = r"""
() => document.querySelectorAll(
  'li.review-item, [class*="review-item"], .ugc-review, [data-testid*="review"] li, [itemprop="review"]'
).length
"""

# Reviews are lazy-loaded: only the first batch ships in JSON-LD, the rest
# behind a "Show More Reviews" control (no separate review URL/tab exists).
# Scoped to a review-ish ancestor so it doesn't fire on an unrelated
# "Show more" control elsewhere on the page (e.g. specs).
_JS_CLICK_SHOW_MORE_REVIEWS = r"""
() => {
  const re = /show more review|load more review|see more review|more reviews|show more|load more/i;
  const btns = Array.from(document.querySelectorAll('button, a[role="button"], a'));
  for (const b of btns) {
    const t = (b.innerText || '').trim();
    if (!t || !re.test(t)) continue;
    let el = b, scoped = false;
    for (let d = 0; d < 6 && el; d++, el = el.parentElement) {
      const cls = (el.className || '').toString().toLowerCase();
      const id = (el.id || '').toLowerCase();
      if (cls.includes('review') || cls.includes('ugc') || id.includes('review')) { scoped = true; break; }
    }
    if (scoped) {
      b.scrollIntoView({block: 'center'});
      b.click();
      return true;
    }
  }
  return false;
}
"""


@dataclass
class EngineConfig:
    search_text: str
    marketplace: str = "bestbuy.com"
    exclude_keywords: list[str] = field(default_factory=list)
    max_pages: int = 1
    max_products: int = 20
    fetch_reviews: bool = True
    # Ceiling on "Show More Reviews" clicks per product (see
    # _load_all_reviews); previously a hardcoded local SAFETY_CAP with no
    # request-level override.
    review_click_cap: int = 150
    headless: bool = False
    browser_channel: str = "chrome"
    chrome_profile_dir: str | None = None
    nav_timeout_ms: int = 60_000
    debug_dir: str | None = None
    # Concurrent products (new tab per product, same browser context).
    # Defaults to sequential; not yet validated for anti-bot impact at >1.
    product_concurrency: int = 1
    # Previously read settings.captcha_wait_seconds directly instead of its
    # own field, unlike Alibaba/Amazon/Instagram/Samsung -- brought in line
    # with them as part of migrating onto app.captcha's CaptchaManager.
    captcha_wait_seconds: int = 300
    # The orchestrator's job_id, so a CAPTCHA pause is attributable to a job
    # in app/captcha/'s operator-facing challenge list.
    job_id: str = ""


class BestBuyEngine:
    def __init__(self, cfg: EngineConfig) -> None:
        self.cfg = cfg
        self.pages_processed = 0
        self.requests_sent = 0
        self.stats = RunStats()
        self.hooks = None  # optional incremental-storage/resume hooks, see app.storage.incremental
        self.emit_filter = None  # adapter post-filter: products it would drop are not stored
        # Set the first time a CAPTCHA/interstitial is confirmed unresolvable
        # this run (see _wait_manual_solve). bestbuy.com is single-domain, so
        # unlike Alibaba's per-seller subdomains a plain flag (not a per-host
        # set) is enough: once confirmed, every concurrently-scraped product
        # candidate fails fast instead of each independently running its own
        # full detect-notify-handle_challenge() cycle (which would otherwise
        # create and notify a separate CAPTCHA challenge per product).
        self._captcha_block_confirmed = False
        # Serializes the detect-and-notify sequence in _wait_manual_solve so
        # concurrently-scraped candidates can't all observe
        # _captcha_block_confirmed as False and each start their own full
        # handle_challenge() call before the first one has set it -- see the
        # identical fix/comment on SamsungEngine._captcha_lock.
        self._captcha_lock = asyncio.Lock()

    async def _already_completed(self, product_id: str) -> bool:
        """Resume: a product an earlier run finished (recently) is not
        scraped again. Best Buy's product id is reliably derivable from the
        URL alone (parsing.product_id_from_url, the same precedence the
        final model itself uses), so this is checked before any navigation,
        not a post-scrape guess."""
        if self.hooks is None or not product_id:
            return False
        try:
            done = await self.hooks.product_completed("bestbuy", product_id)
        except Exception as exc:
            _log.warning("event=resume_check_failed product_id=%s error=%s", product_id, exc)
            return False
        if done:
            self.stats.product(product_id).finish("skipped_completed")
            _log.info("event=product_skipped_completed product_id=%s", product_id)
        return bool(done)

    async def _emit(self, model: dict) -> None:
        """Hand a finished product to incremental storage; never fails the run."""
        if self.hooks is None:
            return
        try:
            if self.emit_filter is not None and not self.emit_filter(model):
                return
            await self.hooks.product_scraped("bestbuy", model)
        except Exception as exc:
            _log.warning("event=incremental_store_failed product_id=%s error=%s",
                         model.get("product_id"), exc)

    async def run(self) -> list[dict]:
        cfg = self.cfg
        _log.info("event=engine_start search=%r max_pages=%s max_products=%s headless=%s",
                  cfg.search_text, cfg.max_pages, cfg.max_products, cfg.headless)
        models: list[dict] = []
        launch_args = ["--disable-blink-features=AutomationControlled", "--start-maximized"]

        async with async_playwright() as pw:
            async def _on_context(c):
                try:
                    await c.add_cookies([
                        {"name": "intl_splash", "value": "false", "domain": ".bestbuy.com", "path": "/"},
                        {"name": "country_selection", "value": "US", "domain": ".bestbuy.com", "path": "/"},
                    ])
                    _log.info("event=region_cookies_injected")
                except Exception as cookie_exc:
                    _log.warning("event=cookie_injection_failed error=%s", cookie_exc)
                await c.add_init_script(_STEALTH)

            ctx, browser, route = await net_routing.open_routed_context(
                pw, "bestbuy", headless=cfg.headless, channel=cfg.browser_channel,
                profile_dir=cfg.chrome_profile_dir, user_agent=random_user_agent(UA),
                launch_args=launch_args, on_context=_on_context)
            _log.info("event=browser_launched route=%s", route.value)

            try:
                await self._prime_region(ctx)
                urls = await self._search(ctx)
                _log.info("event=discovery_done urls=%d", len(urls))
                target = urls[:cfg.max_products] if cfg.max_products > 0 else urls
                sem = asyncio.Semaphore(max(1, cfg.product_concurrency))

                async def _scrape_one(url: str) -> dict | None:
                    pid = parsing.product_id_from_url(url)
                    if await self._already_completed(pid):
                        return None
                    ps = self.stats.product(pid or url[:60])
                    async with sem:
                        # Captured only after acquiring the semaphore: under
                        # product_concurrency > 1 a sibling product can mutate
                        # this shared counter while this one waits on the gate,
                        # so snapshotting earlier made ps.requests unreliable.
                        requests_before = self.requests_sent
                        page = await ctx.new_page()
                        try:
                            model = await self._scrape_product(page, url)
                            if model and model.get("product_name"):
                                ps.reviews_extracted = len(model.get("reviews", []))
                                ps.requests = self.requests_sent - requests_before
                                ps.finish("done")
                                model["scrape_stats"] = ps.as_dict()
                                _log.info("event=product_done id=%s reviews=%d",
                                          model.get("product_id"), len(model.get("reviews", [])))
                                await self._emit(model)
                                return model
                            ps.finish("failed")
                        except Exception as exc:
                            ps.finish("failed")
                            _log.error("event=product_failed url=%s error=%s", url[:90], exc)
                            # Stack trace at debug only -- keeps the warning/error-
                            # level summary line unchanged, but lets triage tell a
                            # genuine parsing bug apart from a network/Akamai-style
                            # failure when debug logging is enabled.
                            _log.debug("event=product_failed_trace url=%s", url[:90], exc_info=True)
                        finally:
                            try:
                                await page.close()
                            except Exception:
                                pass
                            await asyncio.sleep(random.uniform(1.0, 2.0))
                        return None

                results = await asyncio.gather(*(_scrape_one(u) for u in target))
                models.extend(m for m in results if m is not None)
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

        run = self.stats.summary(self.requests_sent)
        _log.info("event=engine_done products=%d requests=%d reviews_scraped=%d seconds=%s "
                  "reviews_per_minute=%s avg_seconds_per_product=%s",
                  len(models), self.requests_sent, run["reviews_scraped"], run["execution_seconds"],
                  run["reviews_per_minute"], run["avg_seconds_per_product"])
        return models

    async def _search(self, ctx) -> list[str]:
        cfg = self.cfg
        excludes = [k.lower() for k in cfg.exclude_keywords if k]
        found: list[str] = []
        seen: set = set()
        page = await ctx.new_page()
        try:
            for page_no in range(1, max(1, cfg.max_pages) + 1):
                url = parsing.search_url(cfg.search_text, page_no)
                _log.info("event=search_page page=%d url=%s", page_no, url[:110])
                links, blocked = await self._load_search_links(page, url)
                if blocked:
                    _log.warning("event=search_blocked page=%d", page_no)
                    break
                self.pages_processed += 1
                added = 0
                for href in links:
                    pid = parsing.product_id_from_url(href)
                    if not pid or pid in seen:
                        continue
                    seen.add(pid)
                    found.append(href)
                    added += 1
                    if cfg.max_products > 0 and len(found) >= cfg.max_products:
                        break
                _log.info("event=search_extract page=%d added=%d total=%d", page_no, added, len(found))
                if cfg.max_products > 0 and len(found) >= cfg.max_products:
                    break
                if not links:
                    break
        finally:
            try:
                await page.close()
            except Exception:
                pass
        return found

    async def _load_search_links(self, page: Page, url: str):
        cfg = self.cfg
        attempts = 3
        any_page_loaded = False
        last_nav_error: Exception | None = None
        # Cap per-attempt navigation so an unreachable/timed-out Best Buy fails fast
        # instead of hanging the full nav timeout on every retry.
        goto_timeout = min(cfg.nav_timeout_ms, 30_000)
        for attempt in range(1, attempts + 1):
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=goto_timeout)
                self.requests_sent += 1
                any_page_loaded = True
                if await self._ensure_us_region(page):
                    await page.goto(url, wait_until="domcontentloaded", timeout=goto_timeout)
                    self.requests_sent += 1
                await page.wait_for_timeout(2500 + attempt * 1000)
                try:
                    # Wait for real product-tile links (alphanumeric-SKU
                    # "/product/" or legacy numeric ".p" URLs) rather than any
                    # "/site/" link: "/site/" also matches nav chrome (e.g.
                    # "/site/deals") already present before the grid hydrates,
                    # so waiting on it resolves instantly and we'd scrape too early.
                    await page.wait_for_selector("a[href*='/product/'], a[href*='.p']", timeout=12000)
                except Exception:
                    pass
                # The result grid continues to hydrate/lazy-render for several
                # seconds after the first product link appears; scroll twice
                # with pauses so later tiles in the grid render before we read
                # the DOM (observed live: ~8-12s total needed via the proxy).
                await page.evaluate("window.scrollBy(0, 1200)")
                await page.wait_for_timeout(1800)
                await page.evaluate("window.scrollBy(0, 1200)")
                await page.wait_for_timeout(1800)
            except Exception as exc:
                _log.warning("event=search_page_failed attempt=%d/%d error=%s", attempt, attempts, exc)
                last_nav_error = exc
                await asyncio.sleep(random.uniform(1.5, 2.5))
                continue
            if access_challenge.classify_text(await self._text(page), extra_captcha=_EXTRA_CAPTCHA_TEXT).blocked:
                # Previously gave up immediately; now attempts the same
                # bounded recovery/human hand-off as a blocked product page.
                if not await self._wait_manual_solve(page):
                    return [], True
            links = await self._eval(page, _JS_LINKS, [], cfg.max_products * 3 if cfg.max_products else 60) or []
            if links:
                return links, False
            _log.info("event=search_empty_retry attempt=%d/%d", attempt, attempts)
            await asyncio.sleep(random.uniform(1.5, 2.5))
        _log.warning("event=bestbuy_unreachable_or_empty url=%s hint=%s", url[:90],
                     "bestbuy.com may be timing out / geo-blocked from this network; "
                     "a US IP (VPN/proxy) is usually required")
        if not any_page_loaded and last_nav_error is not None:
            # Every attempt failed to even load the page (proxy down/timed
            # out, DNS, connection reset, ...) -- previously this fell
            # through to `return [], False` just like a query that genuinely
            # has no results, so the job finished "completed" with 0
            # products and no visible sign anything went wrong. Re-raising
            # lets it reach Orchestrator._status_for_exception, which
            # already classifies a "net::err_*" message as
            # JobStatus.network_error instead of a false completed/failed.
            raise last_nav_error
        return [], False

    async def _ensure_us_region(self, page: Page) -> bool:
        try:
            text = (await self._text(page)).lower()
        except Exception:
            text = ""
        is_splash = "choose a country" in text or "select your country" in text
        if not is_splash:
            # Previously matched raw "united states"+"canada" co-occurrence
            # anywhere in the first 4000 chars of page text -- ordinary
            # footers with a country-switcher link satisfy that too, costing
            # a false-positive extra navigation. Narrowed to require the
            # co-occurrence live inside a dialog/modal-role element or a
            # country-switcher-specific class, not just anywhere on the page.
            for sel in (
                "[role='dialog']", "[role='alertdialog']",
                ".country-selector", ".region-select", ".geo-splash",
                "[class*='country-select']", "[class*='region-modal']",
            ):
                try:
                    loc = page.locator(sel).first
                    if not await loc.count():
                        continue
                    region_text = (await loc.inner_text()).lower()
                except Exception:
                    continue
                if "united states" in region_text and "canada" in region_text:
                    is_splash = True
                    break
        if not is_splash:
            return False
        for sel in (
            "a.us-link",
            "a[href*='bestbuy.com/']:has-text('United States')",
            "a:has-text('United States')",
            "text=United States",
        ):
            try:
                loc = page.locator(sel).first
                if await loc.count():
                    await loc.click(timeout=5000)
                    try:
                        await page.wait_for_load_state("networkidle", timeout=15000)
                    except Exception:
                        await page.wait_for_load_state("domcontentloaded", timeout=15000)
                    await page.wait_for_timeout(1500)
                    _log.info("event=country_selected country=US")
                    return True
            except Exception:
                continue
        _log.warning("event=country_select_failed splash_detected_but_no_us_link")
        return False

    async def _scrape_product(self, page: Page, url: str) -> dict | None:
        cfg = self.cfg
        if not await self._goto_retry(page, url):
            return None
        if await self._ensure_us_region(page):
            await self._goto_retry(page, url)
        if access_challenge.classify_text(await self._text(page), extra_captcha=_EXTRA_CAPTCHA_TEXT).blocked:
            if not await self._wait_manual_solve(page):
                _log.warning("event=product_blocked url=%s", url[:90])
                return None

        # Wait for the product title, then scroll so lazy specs/reviews render.
        try:
            await page.wait_for_selector("h1", timeout=12000)
        except Exception:
            pass
        await self._load_full_page(page)

        script_texts = await self._script_texts(page)
        blocks = parsing.parse_blocks(script_texts)
        info = parsing.product_from_blocks(blocks)
        ld_reviews = parsing.reviews_from_blocks(blocks) if cfg.fetch_reviews else []

        dom = await self._eval(page, _JS_DOM, {}) or {}
        if not info["product_name"] and dom.get("title"):
            info["product_name"] = parsing.clean_text(dom["title"])
        if not info["brand"] and dom.get("brand"):
            info["brand"] = parsing.clean_text(dom["brand"])
        if not info["description"] and dom.get("description"):
            info["description"] = parsing.clean_text(dom["description"])
        if info["price_amount"] is None and dom.get("priceText"):
            info["price_amount"] = parsing.parse_price(dom["priceText"])
        if info["original_price"] is None and dom.get("regularPriceText"):
            info["original_price"] = parsing.parse_price(dom["regularPriceText"])
        if not info["availability"]:
            avail = (dom.get("availabilityText") or "").lower()
            if "add to cart" in avail:
                info["availability"] = "in_stock"
            elif "sold out" in avail or "unavailable" in avail:
                info["availability"] = "out_of_stock"
        if info["average_rating"] is None and dom.get("ratingValue") is not None:
            info["average_rating"] = dom["ratingValue"]
        if info["total_reviews"] is None and dom.get("reviewCount") is not None:
            info["total_reviews"] = dom["reviewCount"]
        info["images"].extend(dom.get("images", []))
        info["images"] = parsing.dedupe_images(info["images"])
        for vid in dom.get("videos", []):
            if vid not in info["videos"]:
                info["videos"].append(vid)

        specs = await self._eval(page, _JS_SPECS, {}) or {}

        reviews = ld_reviews
        show_more_clicks = 0
        if cfg.fetch_reviews:
            show_more_clicks = await self._load_all_reviews(page)
            dom_reviews_raw = await self._eval(page, _JS_REVIEWS, []) or []
            dom_reviews = self._normalize_dom_reviews(dom_reviews_raw)
            if dom_reviews:
                reviews = parsing.merge_reviews(ld_reviews, dom_reviews)
            _log.info("event=reviews_collected ld=%d dom=%d merged=%d show_more_clicks=%d",
                      len(ld_reviews), len(dom_reviews), len(reviews), show_more_clicks)

        # Manufacturer/warranty come from the spec table already captured
        # above; delivery/trade-in are parsed from the page's own visible
        # text since there's no reliable fixed selector for them. All four
        # stay None/empty when not actually present, never guessed.
        page_text = await self._text(page)
        manufacturer = parsing.extract_manufacturer(specs, info["brand"])
        warranty = parsing.extract_warranty(specs, page_text)
        delivery = parsing.extract_delivery(page_text)
        trade_in = parsing.extract_trade_in(page_text)
        if not info["seller_name"]:
            info.update(parsing.extract_seller(page_text))

        pid = parsing.product_id_from_url(url) or info.get("sku")
        return {
            "url": url.split("?")[0],
            "product_id": pid,
            "scraped_at": datetime.now(timezone.utc).isoformat(),
            "product_name": info["product_name"],
            "brand": info["brand"],
            "description": info["description"],
            "model_number": info["model_number"] or info["sku"],
            "specifications": specs,
            "manufacturer": manufacturer,
            "warranty": warranty,
            "delivery": delivery,
            "trade_in": trade_in,
            "images": info["images"],
            "videos": info["videos"],
            "availability": info["availability"],
            "stock_quantity": info["stock_quantity"],
            "price": {"currency": "USD", "selling_price": info["price_amount"],
                      "original_price": info["original_price"]},
            "ratings": {"average_rating": info["average_rating"], "total_reviews": info["total_reviews"]},
            "reviews": reviews,
            "seller": {"name": info["seller_name"], "seller_id": info["seller_id"], "url": info["seller_url"]},
        }

    async def _prime_region(self, ctx) -> None:
        cfg = self.cfg
        page = await ctx.new_page()
        try:
            await page.goto("https://www.bestbuy.com/", wait_until="domcontentloaded",
                            timeout=min(cfg.nav_timeout_ms, 30_000))
            self.requests_sent += 1
            await page.wait_for_timeout(2500)
            await self._ensure_us_region(page)
        except Exception as exc:
            _log.warning("event=region_prime_failed error=%s", exc)
            _log.debug("event=region_prime_failed_trace", exc_info=True)
        finally:
            try:
                await page.close()
            except Exception:
                pass

    async def _load_full_page(self, page: Page) -> None:
        for _ in range(6):
            try:
                await page.evaluate("window.scrollBy(0, 1400)")
                await page.wait_for_timeout(700)
            except Exception:
                break
        try:
            await page.evaluate("window.scrollTo(0, 0)")
        except Exception:
            pass
        await page.wait_for_timeout(500)

    async def _load_all_reviews(self, page: Page) -> int:
        """Best Buy lazy-loads reviews behind a "Show More Reviews"-style
        control rather than a URL-paginated listing (no separate review
        page/tab was found, and a proxy outage on product pages prevented
        inspecting any backing network request - see report): click it
        repeatedly, re-checking the rendered review-node count each time, so
        every available review ends up in the DOM for _JS_REVIEWS to read.
        Stops when the control disappears, the count stops growing for two
        consecutive clicks, or a generous safety cap is hit (a ceiling, not
        an expected page count - consistent with this codebase's
        completeness-first review pagination elsewhere, e.g. Alibaba's
        next-button loop and Flipkart's page-by-page review listing).
        Returns the number of successful clicks, for logging."""
        SAFETY_CAP = self.cfg.review_click_cap
        clicks = 0
        prev_count = -1
        stagnant = 0
        for _ in range(SAFETY_CAP):
            count = await self._eval(page, _JS_REVIEW_COUNT, 0)
            if count == prev_count:
                stagnant += 1
                if stagnant >= 2:
                    break
            else:
                stagnant = 0
            prev_count = count
            clicked = await self._eval(page, _JS_CLICK_SHOW_MORE_REVIEWS, False)
            if not clicked:
                break
            clicks += 1
            await page.wait_for_timeout(1200)
        return clicks

    @staticmethod
    def _normalize_dom_reviews(rows: list) -> list[dict]:
        out = []
        for r in rows or []:
            text = (r.get("text") or "").strip()
            if not text and r.get("rating") is None:
                continue
            out.append({
                "review_id": None,
                "rating": r.get("rating"),
                "title": (r.get("title") or "").strip() or None,
                "review_text": text or None,
                "reviewer_name": (r.get("reviewer") or "").strip() or None,
                "posted_date": parsing._norm_date(r.get("date")),
                "verified_purchase": bool(r.get("verified")),
                "helpful_count": None,
            })
        # DOM review cards carry no identifier, so duplicates (the same card
        # matched twice by overlapping selectors) are only catchable by the
        # composite key - same review_key used for the JSON-LD source.
        seen: set = set()
        deduped: list[dict] = []
        for r in out:
            k = parsing.review_key(r)
            if k in seen:
                continue
            seen.add(k)
            deduped.append(r)
        return deduped

    async def _script_texts(self, page: Page) -> list[str]:
        texts: list[str] = []
        try:
            texts.extend(await page.locator('script[type="application/ld+json"]').all_inner_texts())
        except Exception:
            pass
        for sel in ("script#__NEXT_DATA__", 'script[id*="__NEXT_DATA__"]'):
            try:
                loc = page.locator(sel)
                if await loc.count():
                    texts.append(await loc.first.inner_text())
            except Exception:
                pass
        return texts

    async def _goto_retry(self, page: Page, url: str, attempts: int = 3) -> bool:
        for i in range(1, attempts + 1):
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=self.cfg.nav_timeout_ms)
                self.requests_sent += 1
                return True
            except Exception as exc:
                # No fix for the Akamai block itself (out of scope) -- just a
                # log tag so a navigation timeout can be told apart from other
                # errors (DNS/connection-reset, often how an Akamai-style
                # block shows up) during triage.
                kind = "timeout" if "Timeout" in type(exc).__name__ else "network"
                _log.warning("event=goto_retry attempt=%d/%d url=%s kind=%s error=%s",
                             i, attempts, url[:70], kind, exc)
                await page.wait_for_timeout(1500)
        return False

    async def _wait_manual_solve(self, page: Page) -> bool:
        """True once cleared; False if headless (nobody to hand off to) or not
        cleared in time -- never raises, so both call sites keep their
        existing "if not cleared, treat this page as blocked" handling.

        Fails fast, without starting a new handle_challenge() cycle, once a
        block is confirmed unresolvable this run -- see
        self._captcha_block_confirmed."""
        if self._captcha_block_confirmed:
            return False

        async def _clear_check() -> bool:
            return not access_challenge.classify_text(
                await self._text(page), extra_captcha=_EXTRA_CAPTCHA_TEXT).blocked

        async with self._captcha_lock:
            if self._captcha_block_confirmed:
                return False
            try:
                await captcha_manager.handle_challenge(
                    platform="bestbuy", job_id=self.cfg.job_id, page_text=await self._text(page),
                    headless=self.cfg.headless, wait_for_clear=_clear_check,
                    wait_seconds=self.cfg.captcha_wait_seconds,
                )
            except CaptchaUnresolvedError:
                self._captcha_block_confirmed = True
                return False
        return True

    async def _text(self, page: Page) -> str:
        try:
            return await page.locator("body").inner_text(timeout=5000)
        except Exception:
            return ""

    async def _eval(self, page: Page, script: str, default=None, *args):
        try:
            return await page.evaluate(script, *args)
        except Exception:
            return default