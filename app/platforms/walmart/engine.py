from __future__ import annotations

import asyncio
import hashlib
import json
import random
from dataclasses import dataclass, field
from datetime import date

from playwright.async_api import Page, async_playwright

from app.captcha.manager import CaptchaUnresolvedError, captcha_manager
from app.core.logging import get_logger
from app.platforms import access_challenge, net_routing
from app.platforms.browser import random_user_agent
from app.platforms.perf import RunStats
from app.platforms.walmart import parsing

_log = get_logger("walmart.engine")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_STEALTH = """
Object.defineProperty(Navigator.prototype, 'webdriver', { get: () => undefined, configurable: true, enumerable: true });
window.chrome = window.chrome || { runtime: {} };
"""
# Access-challenge detection is centralized in app.platforms.access_challenge;
# these are Walmart-specific phrasings not already in the shared baseline.
_EXTRA_CAPTCHA_TEXT = ("verify your identity", "verify you are")

_JS_CARDS = r"""
() => {
  const out = []; const seen = new Set();
  for (const link of document.querySelectorAll("a[href*='/ip/']")) {
    const href = link.href || "";
    const m = href.match(/\/ip\/(?:[^/?#]+\/)?(\d+)/);
    if (!m) continue;
    const id = m[1]; if (seen.has(id)) continue; seen.add(id);
    out.push({id, href, name: (link.innerText || "").trim()});
  }
  return out;
}
"""
# Walmart's product JSON almost certainly carries its own currency field, but
# its exact path was never confirmed live (proxy access was down during
# development -- see parsing.py's field-path notes), so this intentionally
# keys off the one signal already known for certain -- the configured
# marketplace domain -- rather than guessing at an unverified JSON path.
# Only "walmart.com" (USD) is actually supported/reachable today; this map
# exists so a future non-US domain can't silently inherit the wrong currency
# with nothing to catch it, the way a bare hardcode would.
_CURRENCY_BY_MARKETPLACE_DOMAIN = {
    "walmart.com": "USD",
}


def _currency_for_marketplace(marketplace: str) -> str:
    domain = (marketplace or "").strip().lower()
    return _CURRENCY_BY_MARKETPLACE_DOMAIN.get(domain, "USD")


_JS_MEDIA = r"""
() => {
  const img = [...document.querySelectorAll("img")].map(x => x.currentSrc || x.src).filter(x => x && x.startsWith("http"));
  const vid = [...document.querySelectorAll("video, video source")].map(x => x.currentSrc || x.src).filter(x => x && x.startsWith("http"));
  return {images: [...new Set(img)], videos: [...new Set(vid)]};
}
"""


@dataclass
class EngineConfig:
    search_text: str
    marketplace: str = "walmart.com"
    exclude_keywords: list[str] = field(default_factory=list)
    max_pages: int = 1
    # 0 (or any value <= 0) means "unlimited" -- see run()'s
    # `products[:cfg.max_products] if cfg.max_products > 0 else products`,
    # the one site that actually implements this convention. Not enforced
    # anywhere else, so an unlimited run is still only indirectly bounded by
    # max_pages/the search listing's own size.
    max_products: int = 20
    fetch_reviews: bool = True
    review_sort: str = "submission-desc"
    # Start of the requested date window (None = collect all time). Only used
    # to stop early when review_sort is confirmed newest-first ("submission-desc").
    review_window_start: date | None = None
    headless: bool = False
    browser_channel: str = "chrome"
    chrome_profile_dir: str | None = None
    nav_timeout_ms: int = 60_000
    debug_dir: str | None = None
    # Concurrent products (new tab per product, same browser context, same
    # bounded-semaphore pattern used elsewhere in this codebase). Default 1
    # (= today's fully sequential behaviour, zero change) since this platform
    # has not been live-validated for anti-bot impact under concurrency --
    # raise it deliberately once that's checked, same reasoning as Samsung's
    # equivalent setting.
    product_concurrency: int = 1
    # Previously read settings.captcha_wait_seconds directly instead of its
    # own field, unlike Alibaba/Amazon/Instagram/Samsung -- brought in line
    # with them as part of migrating onto app.captcha's CaptchaManager.
    captcha_wait_seconds: int = 300
    # The orchestrator's job_id, so a CAPTCHA pause is attributable to a job
    # in app/captcha/'s operator-facing challenge list.
    job_id: str = ""
    # Previously hardcoded random.uniform() ranges inline (unlike
    # review_sort/product_concurrency, which are already configurable) --
    # exposed here so ops can tune/back off further if anti-bot pressure
    # increases, without a code change. Defaults match the prior hardcoded
    # values exactly, so behaviour is unchanged unless explicitly overridden.
    product_delay_range: tuple[float, float] = (1.0, 2.0)
    review_page_delay_range: tuple[float, float] = (0.8, 1.5)


class WalmartEngine:
    def __init__(self, cfg: EngineConfig) -> None:
        self.cfg = cfg
        self.pages_processed = 0
        self.requests_sent = 0
        self.stats = RunStats()
        # Optional orchestrator hooks (incremental storage / resume); see
        # app.storage.incremental.
        self.hooks = None
        self.emit_filter = None  # adapter post-filter: products it would drop are not stored

    async def _already_completed(self, product_id: str) -> bool:
        """Resume: a product an earlier run finished (recently) is not
        scraped again. Walmart's search cards already carry the real
        product_id, so this is a true skip, not a guess."""
        if self.hooks is None or not product_id:
            return False
        try:
            done = await self.hooks.product_completed("walmart", product_id)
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
            await self.hooks.product_scraped("walmart", model)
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
                await c.add_init_script(_STEALTH)

            ctx, browser, route = await net_routing.open_routed_context(
                pw, "walmart", headless=cfg.headless, channel=cfg.browser_channel,
                profile_dir=cfg.chrome_profile_dir, user_agent=random_user_agent(UA),
                launch_args=launch_args, on_context=_on_context)
            _log.info("event=browser_launched route=%s", route.value)

            try:
                products = await self._search(ctx)
                _log.info("event=discovery_done products=%d", len(products))
                target = products[:cfg.max_products] if cfg.max_products > 0 else products
                sem = asyncio.Semaphore(max(1, cfg.product_concurrency))

                async def _scrape_one(base: dict) -> dict | None:
                    pid = base.get("product_id")
                    if await self._already_completed(pid):
                        return None
                    ps = self.stats.product(pid or "unknown")
                    requests_before = self.requests_sent
                    async with sem:
                        page = await ctx.new_page()
                        try:
                            model = await self._scrape_product(page, base)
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
                            _log.error("event=product_failed id=%s error=%s", base.get("product_id"), exc)
                            # Stack trace at debug only -- keeps the error-level
                            # summary line unchanged, but lets triage tell a
                            # genuine parsing bug apart from a network failure.
                            _log.debug("event=product_failed_trace id=%s", base.get("product_id"), exc_info=True)
                        finally:
                            try:
                                await page.close()
                            except Exception:
                                pass
                            await asyncio.sleep(random.uniform(*cfg.product_delay_range))
                        return None

                results = await asyncio.gather(*(_scrape_one(b) for b in target))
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

    async def _search(self, ctx) -> list[dict]:
        cfg = self.cfg
        excludes = [k.lower() for k in cfg.exclude_keywords if k]
        found: dict[str, dict] = {}
        any_page_loaded = False
        last_nav_error: Exception | None = None
        page = await ctx.new_page()
        try:
            for page_no in range(1, max(1, cfg.max_pages) + 1):
                url = parsing.search_url(cfg.search_text, page_no)
                _log.info("event=search_page page=%d url=%s", page_no, url[:110])
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=cfg.nav_timeout_ms)
                    self.requests_sent += 1
                    await page.wait_for_timeout(3000)
                    any_page_loaded = True
                except Exception as exc:
                    _log.warning("event=search_page_failed page=%d error=%s", page_no, exc)
                    last_nav_error = exc
                    continue
                if access_challenge.classify_text(await self._text(page), extra_captcha=_EXTRA_CAPTCHA_TEXT).blocked:
                    if not await self._wait_manual_solve(page):
                        _log.warning("event=search_blocked page=%d (captcha/verification)", page_no)
                        break
                self.pages_processed += 1
                props = await self._next_data(page)
                items = parsing.search_items(props)
                bases = [parsing.base_product(i, cfg.search_text) for i in items]
                if not bases:
                    cards = await self._eval(page, _JS_CARDS, [])
                    bases = [{"product_id": str(c.get("id")), "product_name": c.get("name") or None,
                              "product_url": c.get("href"), "images": [], "search_query": cfg.search_text}
                             for c in cards if c.get("id")]
                page_pids = {b.get("product_id") for b in bases if b.get("product_id")}
                already_seen_pids = page_pids & found.keys()
                added = 0
                for b in bases:
                    pid = b.get("product_id")
                    if not pid or pid in found:
                        continue
                    name = (b.get("product_name") or "").lower()
                    if excludes and any(k in name for k in excludes):
                        continue
                    found[pid] = b
                    added += 1
                    if cfg.max_products > 0 and len(found) >= cfg.max_products:
                        break
                _log.info("event=search_extract page=%d added=%d total=%d", page_no, added, len(found))
                if cfg.max_products > 0 and len(found) >= cfg.max_products:
                    break
                if not bases:
                    break
                if page_pids and page_pids <= already_seen_pids:
                    # Every product id on this page was already in `found`
                    # before this page was even processed -- a stuck/duplicate
                    # pagination cursor, not merely a page where every item
                    # happened to match exclude_keywords (that case still
                    # continues, since later pages may differ). Previously
                    # this re-parsed the same already-seen items for the rest
                    # of the max_pages budget.
                    _log.info("event=search_pagination_stuck page=%d - stopping early", page_no)
                    break
                await page.wait_for_timeout(1500)
        finally:
            try:
                await page.close()
            except Exception:
                pass
        if not any_page_loaded and last_nav_error is not None:
            # Every search page failed to even load (proxy down/timed out,
            # DNS, connection reset, ...) -- previously this fell through to
            # `return []` just like a query that genuinely has no results,
            # so the job finished "completed" with 0 products and no visible
            # sign that anything went wrong. Re-raising here lets it reach
            # Orchestrator._status_for_exception, which already classifies a
            # "net::err_*" message as JobStatus.network_error instead of a
            # false completed/failed.
            raise last_nav_error
        return list(found.values())

    async def _scrape_product(self, page: Page, base: dict) -> dict | None:
        cfg = self.cfg
        url = base.get("product_url")
        if not url:
            return None
        await page.goto(url, wait_until="domcontentloaded", timeout=cfg.nav_timeout_ms)
        self.requests_sent += 1
        await page.wait_for_timeout(2500)
        body = await self._text(page)
        if access_challenge.classify_text(body, extra_captcha=_EXTRA_CAPTCHA_TEXT).blocked:
            if not await self._wait_manual_solve(page):
                _log.warning("event=product_blocked id=%s", base.get("product_id"))
                return None

        props = await self._next_data(page)
        product_data = ((props.get("initialData") or {}).get("data") or {}).get("product") or {}
        detail = parsing.detail_fields(product_data) if product_data else {}
        media = await self._eval(page, _JS_MEDIA, {"images": [], "videos": []}) or {"images": [], "videos": []}
        rating = parsing.rating_from_text(body)
        seller = detail.get("seller") or parsing.seller_from_text(body)

        model = {
            "url": url,
            "product_id": base.get("product_id"),
            "scraped_at": _now(),
            "product_name": parsing.first_value(detail.get("product_name"), base.get("product_name")),
            "brand": parsing.first_value(detail.get("brand"), base.get("brand")),
            "description": detail.get("description"),
            "specifications": detail.get("specifications", {}),
            "model_number": detail.get("model_number"),
            "images": parsing.dedupe_images((detail.get("images") or []) + base.get("images", []) + media.get("images", [])),
            "videos": parsing.unique((detail.get("videos") or []) + media.get("videos", [])),
            "availability": parsing.product_availability_status(detail.get("availability")),
            "color": detail.get("color"),
            "capacity": detail.get("capacity"),
            "variants": detail.get("variants", {}),
            "manufacturer": detail.get("manufacturer"),
            "delivery": detail.get("delivery", {}),
            "warranty": detail.get("warranty", {}),
            "price": {
                "currency": _currency_for_marketplace(cfg.marketplace),
                "selling_price": parsing.first_value(detail.get("price_amount"), base.get("price_amount")),
                "original_price": detail.get("original_price"),
            },
            "ratings": {
                "average_rating": parsing.first_value(detail.get("average_rating"), base.get("average_rating"), rating.get("average_rating")),
                "total_reviews": parsing.first_value(detail.get("total_reviews"), base.get("total_reviews"), rating.get("total_reviews")),
            },
            "reviews": [],
            "seller": seller,
        }

        if cfg.fetch_reviews:
            model["reviews"] = await self._scrape_reviews(page, base.get("product_id"))
        return model

    async def _scrape_reviews(self, page: Page, product_id: str) -> list[dict]:
        cfg = self.cfg
        collected: list[dict] = []
        seen: set = set()
        # Always collect every review page the listing offers, stopping only
        # when a page brings no new reviews (hard safety ceiling of 60 pages).
        for page_no in range(1, 61):
            url = parsing.review_url(product_id, page_no, cfg.review_sort)
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=cfg.nav_timeout_ms)
                self.requests_sent += 1
                await page.wait_for_timeout(2000)
            except Exception:
                break
            body = await self._text(page)
            if access_challenge.classify_text(body, extra_captcha=_EXTRA_CAPTCHA_TEXT).blocked:
                # Previously gave up immediately; now attempts the same
                # bounded recovery/human hand-off as a blocked product page.
                if not await self._wait_manual_solve(page):
                    # Distinct from the "new == 0" exhaustion break below --
                    # without this, a block mid-pagination was indistinguishable
                    # in logs from having reached the last page of reviews.
                    _log.warning("event=reviews_blocked product_id=%s page=%d", product_id, page_no)
                    break
            props = await self._next_data(page)
            raws = parsing.find_review_array(props) if props else []
            parsed = [parsing.parse_review(r) for r in raws]
            new = 0
            for rev in parsed:
                # Previously truncated review_text to 60 chars before keying --
                # two distinct reviews sharing a short, common opening line
                # (e.g. "Great product!") collided and one was silently
                # dropped. Hash the FULL text instead (keeps the key small and
                # hashable) and fold in rating too, for a wider fallback key.
                key = rev.get("review_id") or (
                    rev.get("reviewer_name"), rev.get("posted_date"), rev.get("rating"),
                    hashlib.sha256((rev.get("review_text") or "").encode()).hexdigest(),
                )
                if key in seen:
                    continue
                seen.add(key)
                collected.append(rev)
                new += 1
            if new == 0:
                break
            # Early-stop by date: only safe when confirmed newest-first; other
            # sorts (helpful/rating) are not date-ordered and must run to their
            # natural end (new == 0 above) to avoid missing anything.
            if cfg.review_sort == "submission-desc" and cfg.review_window_start is not None:
                page_dates = [date.fromisoformat(d) for r in parsed
                             if (d := r.get("posted_date"))]
                if page_dates and all(d < cfg.review_window_start for d in page_dates):
                    break
            await asyncio.sleep(random.uniform(*cfg.review_page_delay_range))
        return collected

    async def _next_data(self, page: Page) -> dict:
        try:
            loc = page.locator("script#__NEXT_DATA__")
            if not await loc.count():
                # Distinct from a present-but-empty/unparseable tag (logged
                # below): the script tag itself is missing, which previously
                # returned {} silently, indistinguishable in logs from "the
                # page genuinely had nothing" -- worth flagging separately
                # since it usually means the page structure/selector itself
                # is wrong, not that this particular page has no data.
                _log.warning("event=next_data_tag_missing url=%s", page.url[:110])
                return {}
            return parsing.page_props(await loc.first.inner_text())
        except Exception as exc:
            _log.warning("event=next_data_failed error=%s", exc)
        return {}

    async def _wait_manual_solve(self, page: Page) -> bool:
        """True once cleared; False if headless (nobody to hand off to) or not
        cleared in time -- never raises, so every call site keeps its existing
        "if not cleared, treat this page as blocked" handling."""
        async def _clear_check() -> bool:
            return not access_challenge.classify_text(
                await self._text(page), extra_captcha=_EXTRA_CAPTCHA_TEXT).blocked

        try:
            await captcha_manager.handle_challenge(
                platform="walmart", job_id=self.cfg.job_id, page_text=await self._text(page),
                headless=self.cfg.headless, wait_for_clear=_clear_check,
                wait_seconds=self.cfg.captcha_wait_seconds,
            )
        except CaptchaUnresolvedError:
            return False
        return True

    async def _text(self, page: Page) -> str:
        try:
            return await page.locator("body").inner_text(timeout=5000)
        except Exception:
            return ""

    async def _eval(self, page: Page, script: str, default=None):
        try:
            return await page.evaluate(script)
        except Exception:
            return default


def _now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()
