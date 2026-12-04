from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote_plus, urljoin, urlparse

from playwright.async_api import (
    Locator,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from app.core.config import settings
from app.core.exceptions import ScrapingError
from app.platforms.browser import proxy_settings
from app.platforms.browser_launch import with_chrome_fallback
from app.platforms.twitter.auth import ensure_authenticated


async def _first_visible_locator(
    root: Page | Locator, selectors: tuple[str, ...], timeout_ms: int
) -> Locator | None:
    for selector in selectors:
        locator = root.locator(selector)
        try:
            await locator.first.wait_for(state="visible", timeout=timeout_ms)
        except PlaywrightTimeoutError:
            continue
        return locator
    return None


@dataclass(frozen=True)
class TwitterEngineConfig:
    search_text: str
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
    remove_duplicates: bool
    base_url: str
    headless: bool
    browser_channel: str
    profile_dir: str
    nav_timeout_ms: int
    captcha_wait_seconds: int


class TwitterEngine:
    def __init__(self, config: TwitterEngineConfig):
        self.cfg = config
        self.warnings: list[str] = []

    async def run(self) -> list[dict]:
        async with async_playwright() as pw:
            proxy = proxy_settings("twitter")
            args = ["--disable-blink-features=AutomationControlled"]

            async def launch():
                Path(self.cfg.profile_dir).mkdir(parents=True, exist_ok=True)
                return await pw.chromium.launch_persistent_context(
                    self.cfg.profile_dir,
                    channel=self.cfg.browser_channel,
                    chromium_sandbox=True,
                    headless=self.cfg.headless,
                    proxy=proxy,
                    viewport={"width": 1440, "height": 900},
                    args=args,
                )

            context = await with_chrome_fallback(
                launch,
                platform="twitter",
                pw=pw,
                profile_dir=self.cfg.profile_dir,
                headless=self.cfg.headless,
                proxy=proxy,
                viewport={"width": 1440, "height": 900},
                extra_args=args,
            )
            try:
                page = context.pages[0] if context.pages else await context.new_page()
                page.set_default_navigation_timeout(self.cfg.nav_timeout_ms)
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
                )
                if not authenticated:
                    raise ScrapingError(
                        "Twitter/X requires an authenticated browser session. Run "
                        "`python -m app.platforms.twitter.auth` once with a visible browser."
                    )

                search_url = self._search_url()
                await page.goto(search_url, wait_until="domcontentloaded")
                articles = await _first_visible_locator(
                    page,
                    ("article[data-testid='tweet']", "article"),
                    self.cfg.nav_timeout_ms,
                )
                if articles is None:
                    self.warnings.append("X returned no visible posts for this search.")
                    return []

                posts: list[dict] = []
                seen_ids: set[str] = set()
                seen_texts: set[str] = set()
                page_limit = self.cfg.max_pages if self.cfg.max_pages > 0 else 50
                for page_number in range(page_limit):
                    count = await articles.count()
                    for index in range(count):
                        post = await self._extract_post(articles.nth(index))
                        if not post or post["post_id"] in seen_ids:
                            continue
                        seen_ids.add(post["post_id"])
                        if not self._matches_filters(post):
                            continue
                        normalized_text = " ".join(post["text"].casefold().split())
                        if self.cfg.remove_duplicates and normalized_text in seen_texts:
                            continue
                        seen_texts.add(normalized_text)
                        posts.append(post)
                        if len(posts) >= self.cfg.max_products:
                            return posts

                    if page_number + 1 >= page_limit:
                        break
                    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    await asyncio.sleep(
                        (settings.twitter_min_delay_seconds + settings.twitter_max_delay_seconds) / 2
                    )
                return posts
            finally:
                await context.close()

    def _search_url(self) -> str:
        tab = self.cfg.search_tab
        tab_filter = {"latest": "live", "media": "media"}.get(tab)
        query = self.cfg.search_text
        if tab_filter:
            query = f"{query} filter:{tab_filter}"
        return f"{self.cfg.base_url.rstrip('/')}/search?q={quote_plus(query)}"

    def _matches_filters(self, post: dict) -> bool:
        text = post["text"].casefold()
        if any(term.casefold() in text for term in self.cfg.exclude_keywords if term):
            return False
        published_at = post.get("published_at")
        if published_at:
            try:
                post_date = datetime.fromisoformat(published_at.replace("Z", "+00:00")).date()
            except ValueError:
                return True
            return self.cfg.start_date <= post_date <= self.cfg.end_date
        return True

    async def _extract_post(self, article: Locator) -> dict | None:
        text_locator = await _first_visible_locator(
            article, ("[data-testid='tweetText']", "div[lang]"), 3_000
        )
        if text_locator is None:
            return None
        try:
            text = (await text_locator.first.inner_text(timeout=3_000)).strip()
        except PlaywrightTimeoutError:
            return None
        if not text:
            return None

        status_links = article.locator("a[href*='/status/']")
        post_id = None
        post_url = None
        for link in await status_links.all():
            href = await link.get_attribute("href")
            match = re.search(r"/status/(\d+)", href or "")
            if match:
                post_id = match.group(1)
                post_url = f"{self.cfg.base_url.rstrip('/')}{href}"
                break
        if not post_id or not post_url:
            return None

        user_block = article.locator("[data-testid='User-Name']")
        author_text = await user_block.inner_text() if await user_block.count() else ""
        handle_match = re.search(r"@([A-Za-z0-9_]+)", author_text)
        author_handle = handle_match.group(1) if handle_match else None
        author_name = author_text.splitlines()[0].strip() if author_text else None

        time_element = article.locator("time").first
        published_at = await time_element.get_attribute("datetime") if await time_element.count() else None
        metrics = await self._engagement(article)
        images = []
        if self.cfg.include_images:
            images = await article.locator("img[src*='pbs.twimg.com/media']").evaluate_all(
                "(nodes) => nodes.map((node) => node.src).filter(Boolean)"
            )
        videos = []
        if self.cfg.include_videos:
            videos = await article.locator("video").evaluate_all(
                "(nodes) => nodes.map((node) => node.currentSrc || node.poster).filter(Boolean)"
            )
        product_urls = []
        if self.cfg.include_product_urls:
            hrefs = await article.locator("a[href]").evaluate_all(
                "(nodes) => nodes.map((node) => node.href).filter(Boolean)"
            )
            for href in hrefs:
                parsed = urlparse(href)
                if parsed.scheme in {"http", "https"} and parsed.hostname not in {
                    "x.com", "www.x.com", "twitter.com", "www.twitter.com", "t.co"
                }:
                    product_urls.append(urljoin(self.cfg.base_url, href))
        if not self.cfg.include_engagement:
            metrics = {}

        return {
            "post_id": post_id,
            "url": post_url,
            "text": text,
            "author_name": author_name,
            "author_handle": author_handle,
            "author_url": f"{self.cfg.base_url.rstrip('/')}/{author_handle}" if author_handle else None,
            "published_at": published_at,
            "engagement": metrics,
            "images": list(dict.fromkeys(images)),
            "videos": list(dict.fromkeys(videos)),
            "product_urls": list(dict.fromkeys(product_urls)),
        }

    @staticmethod
    async def _engagement(article: Locator) -> dict[str, int]:
        metrics: dict[str, int] = {}
        labels = await article.locator("button[aria-label]").evaluate_all(
            "(nodes) => nodes.map((node) => node.getAttribute('aria-label')).filter(Boolean)"
        )
        for label in labels:
            value = re.search(r"([\d,.]+\s*[KMB]?)\s+(repl(?:y|ies)|likes?|reposts?|shares?|views?)",
                              label or "", re.I)
            if not value:
                continue
            raw_number = value.group(1).replace(",", "").replace(" ", "").upper()
            multiplier = 1
            if raw_number[-1:] in {"K", "M", "B"}:
                multiplier = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[raw_number[-1]]
                raw_number = raw_number[:-1]
            count = int(float(raw_number) * multiplier)
            kind = value.group(2).lower()
            key = "comments" if kind.startswith("repl") else (
                "likes" if kind.startswith("like") else
                "shares" if kind.startswith(("repost", "share")) else "views"
            )
            metrics[key] = count
        return metrics
