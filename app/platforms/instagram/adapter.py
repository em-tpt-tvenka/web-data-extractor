from __future__ import annotations

import re

from app.core.config import settings
from app.core.exceptions import ScrapingError
from app.core.logging import get_logger
from app.core.periods import in_window, resolve_window
from app.platforms.base import PlatformAdapter, ScrapeResult
from app.platforms import transcription
from app.platforms.instagram import mapper, parsing
from app.platforms.instagram.engine import EngineConfig, InstagramEngine
from app.platforms.instagram.options import InstagramOptions, config_schema
from app.schemas.config_schema import PlatformConfigSchema
from app.schemas.record import SocialMentionRecord
from app.schemas.scraping import ScrapeJobRequest, SortBy

_log = get_logger("instagram.adapter")

_SUPPORTED_SORTS = {SortBy.relevance, SortBy.newest}


class InstagramAdapter(PlatformAdapter):
    name = "instagram"

    def config_schema(self) -> PlatformConfigSchema:
        return config_schema()

    def validate_options(self, raw: dict) -> InstagramOptions:
        return InstagramOptions(**(raw or {}))

    def validate_request(self, request: ScrapeJobRequest) -> None:
        domain = re.sub(r"^(https?://)?(www\.)?", "", (request.search.marketplace or "").strip().lower())
        if domain.split("/")[0] not in ("instagram.com", "instagram"):
            raise ValueError(f"unsupported Instagram marketplace {request.search.marketplace!r}; "
                             "use 'instagram.com'")
        sort_by = request.scraping_options.sort_by
        if sort_by not in _SUPPORTED_SORTS:
            raise ValueError(f"scraping_options.sort_by {sort_by.value!r} is not available on Instagram; "
                             "use 'relevance' (top posts) or 'newest'")

    # ── scrape ──────────────────────────────────────────────────────────

    async def scrape(
        self, request: ScrapeJobRequest, options: InstagramOptions, run_id: str
    ) -> ScrapeResult:
        window = resolve_window(request.scraping_options.date_range)
        engine = InstagramEngine(self._engine_config(request, options, window, run_id))
        posts = await engine.run()

        duplicates_removed = 0
        if options.remove_duplicates:
            posts, duplicates_removed = self._remove_duplicates(posts)
        if request.scraping_options.sort_by is SortBy.newest:
            posts.sort(key=lambda p: p.get("taken_at") or "", reverse=True)

        if engine.aborted and not posts:
            # Nothing collected because the run itself broke (login, rate limit,
            # closed browser): fail the job instead of exporting an empty file
            # under status "completed".
            raise ScrapingError(f"Instagram run stopped before collecting any post: {engine.aborted}")

        # After every filter, so only posts that reach the output are sent to ElevenLabs.
        transcription_stats = None
        if options.transcribe_videos:
            transcription_stats = await transcription.transcribe_posts(
                posts, language=options.transcription_language, platform="instagram")

        warnings = [f"{f['shortcode']}: {f['error']}" for f in engine.failures]
        if transcription_stats and transcription_stats["stopped_reason"]:
            warnings.append(f"video transcription stopped: {transcription_stats['stopped_reason']}")
        if transcription_stats and transcription_stats["failed"]:
            warnings.append(f"video transcription failed for {transcription_stats['failed']} "
                            f"of {transcription_stats['videos']} video(s)")
        if engine.aborted:
            warnings.append(f"run stopped early ({engine.aborted}); partial results kept")
        if not posts:
            reasons = ", ".join(f"{k}={v}" for k, v in engine.rejected.items()) or "none"
            warnings.append(
                f"no posts kept: {len(engine.candidates)} candidate(s) discovered, "
                f"{engine.posts_visited} visited, rejected by filter: {reasons}"
            )
        _log.info("event=scrape_done candidates=%d visited=%d kept=%d rejected=%s duplicates_removed=%d",
                  len(engine.candidates), engine.posts_visited, len(posts), engine.rejected, duplicates_removed)
        return ScrapeResult(
            raw_products=posts,
            warnings=warnings,
            run_meta={**self._run_meta(request, options, engine, posts, duplicates_removed),
                      "video_transcription": transcription_stats or "not_requested"},
        )

    def to_records(
        self, result: ScrapeResult, request: ScrapeJobRequest, run_id: str
    ) -> list[SocialMentionRecord]:
        records: list[SocialMentionRecord] = []
        for model in result.raw_products:
            records.extend(mapper.build_records(model, request, run_id))
        return records

    # ── config / filters ────────────────────────────────────────────────

    def _engine_config(
        self, request: ScrapeJobRequest, options: InstagramOptions, window, run_id: str = "",
    ) -> EngineConfig:
        opts = request.scraping_options
        return EngineConfig(
            job_id=run_id,
            hashtags=parsing.derive_hashtags(request.search, options.hashtags,
                                             limit=max(6, len(options.hashtags))),
            profiles=options.profiles,
            max_posts=opts.max_products,
            max_pages=opts.max_pages,
            sort_by=opts.sort_by.value,
            include_comments=options.include_comments,
            max_comments=options.max_comments_per_post,
            max_comment_fetch_seconds=settings.instagram_max_comment_fetch_seconds,
            # Influencer / brand / customer classification needs the author's profile.
            fetch_profiles=(options.detect_influencer or options.include_product_urls
                            or bool(set(options.content_types) - {"videos", "public_posts"})),
            keep=lambda post: self.reject_reason(post, request, window),
            keep_final=lambda post: self.final_reject_reason(post, request, options),
            headless=settings.browser_headless,
            browser_channel=settings.instagram_browser_channel,
            # Chrome keeps the original profile; any other browser gets its own,
            # since Edge and Chrome profiles aren't interchangeable.
            chrome_profile_dir=settings.profile_for(
                "instagram" if settings.instagram_browser_channel == "chrome"
                else f"instagram_{settings.instagram_browser_channel}"),
            nav_timeout_ms=settings.nav_timeout_ms,
            captcha_wait_seconds=settings.captcha_wait_seconds,
            min_delay_seconds=settings.instagram_min_delay_seconds,
            max_delay_seconds=settings.instagram_max_delay_seconds,
            username=settings.instagram_username,
            password=settings.instagram_password,
            session_id=settings.instagram_sessionid,
            debug_dir=settings.debug_dir,
        )

    @staticmethod
    def reject_reason(post: dict, request: ScrapeJobRequest, window) -> str | None:
        """None to keep the post, else the reason it is dropped. Missing data
        never rejects (an undated post is kept, an unpriced post is kept)."""
        caption = post.get("caption") or ""
        text = " ".join(filter(None, [caption, post.get("accessibility_caption")]))

        if not in_window(mapper.post_date(post), window):
            return "out_of_date_range"

        for kw in request.filters.exclude_keywords:
            if kw and re.search(rf"(?<![a-z0-9]){re.escape(kw.lower())}(?![a-z0-9])", text.lower()):
                return "excluded_keyword"

        if not parsing.mentions_requested(text, request.search):
            return "not_about_requested_product"

        f = request.filters
        if f.min_price is not None or f.max_price is not None:
            price = parsing.extract_price(caption)
            same_currency = (price is not None and (not f.currency or not price.get("currency")
                                                    or price["currency"] == f.currency.upper()))
            if same_currency:
                if f.min_price is not None and price["amount"] < float(f.min_price):
                    return "price_out_of_range"
                if f.max_price is not None and price["amount"] > float(f.max_price):
                    return "price_out_of_range"
        return None

    @staticmethod
    def final_reject_reason(post: dict, request: ScrapeJobRequest, options: InstagramOptions) -> str | None:
        """Filters that need the enriched post (author profile, text sentiment)."""
        types = mapper.content_types_of(post, request)
        post["content_types"] = types
        if options.content_types and not set(types) & set(options.content_types):
            return "content_type_not_requested"
        wanted = set(options.sentiment_filter)
        if wanted and wanted != {"positive", "negative", "neutral", "mixed"}:
            label = mapper.post_sentiment(post, request)
            post["post_sentiment"] = label
            if label not in wanted:
                return "sentiment_not_requested"
        return None

    @staticmethod
    def _remove_duplicates(posts: list[dict]) -> tuple[list[dict], int]:
        """Same post is always merged by shortcode in the engine; this drops
        reposts - different posts with the same caption - keeping the most
        engaged one."""
        best: dict[str, dict] = {}
        order: list[str] = []
        for p in posts:
            key = mapper.caption_fingerprint(p.get("caption")) or f"code:{p.get('shortcode')}"
            if key not in best:
                best[key] = p
                order.append(key)
            elif (p.get("like_count") or 0) > (best[key].get("like_count") or 0):
                best[key] = p
        kept = [best[k] for k in order]
        return kept, len(posts) - len(kept)

    def _run_meta(self, request: ScrapeJobRequest, options: InstagramOptions,
                  engine: InstagramEngine, posts: list[dict], duplicates_removed: int) -> dict:
        opts = request.scraping_options
        f = request.filters
        price_requested = f.min_price is not None or f.max_price is not None
        by_type: dict[str, int] = {}
        for p in posts:
            by_type[p.get("source_type") or "post"] = by_type.get(p.get("source_type") or "post", 0) + 1
        return {
            "requested": {
                "marketplace": mapper.MARKETPLACE,
                "product": request.search.product,
                "brand": request.search.brand,
                "keywords": request.search.keywords,
                "max_posts": opts.max_products,
                "max_scroll_rounds": opts.max_pages,
                "sort_by": opts.sort_by.value,
                "date_range": opts.date_range.type.value,
                "exclude_keywords": f.exclude_keywords,
                "platform_options": options.model_dump(mode="json"),
            },
            "actual": {
                "hashtags_scanned": engine.cfg.hashtags,
                "profiles_scanned": engine.cfg.profiles,
                "candidates_per_source": engine.sources_scanned,
                "candidates_discovered": len(engine.candidates),
                "posts_visited": engine.posts_visited,
                "products_discovered": engine.posts_visited,
                "products_kept": len(posts),
                "posts_by_type": by_type,
                "filtered_out": engine.rejected,
                "duplicates_removed": duplicates_removed,
                "post_failures": engine.failures,
                "scroll_rounds": engine.pages_processed,
                "stopped_early_reason": engine.aborted,
                "comments_extracted": sum(len(p.get("comments") or []) for p in posts),
                "authors_profiled": sum(1 for p in posts if p.get("author_profile")),
            },
            "filters_applied": {
                "relevance": "caption/hashtags must mention the requested product (or category)",
                "exclude_keywords": "applied_on_caption" if f.exclude_keywords else "not_requested",
                "date_range": "applied_on_post_date",
                "price_range": ("applied_only_when_a_price_is_written_in_the_caption"
                                if price_requested else "not_requested"),
                "remove_duplicates": "reposts_with_identical_caption_dropped"
                if options.remove_duplicates else "not_requested",
                "content_types": options.content_types or "all",
                "sentiment": (options.sentiment_filter
                              if set(options.sentiment_filter) not in (set(), {"positive", "negative", "neutral", "mixed"})
                              else "all"),
                "country": "recorded_on_records_only (Instagram has no country filter)"
                if options.country else "not_requested",
            },
            "notes": {
                "sort_by": "relevance = Instagram's top posts order; newest = sorted by post date "
                           "after collection (Instagram web has no recent-posts tab for hashtags)",
                "comments": "embedded in each post record's 'reviews' (review_type='comment')",
                "influencer": f"influencer = followers >= {options.influencer_min_followers} or verified; "
                              "tiers: nano 1k, micro 10k, macro 100k, mega 1M",
                "currency": "prices only as written in captions / shopping tags; no conversion",
                "specifications": "extracted from caption text only; nothing inferred",
            },
        }
