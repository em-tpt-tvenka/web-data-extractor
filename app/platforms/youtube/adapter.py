from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.core.periods import resolve_window
from app.platforms.base import PlatformAdapter, ScrapeResult
from app.platforms.youtube import mapper, parsing
from app.platforms.youtube.engine import YouTubeEngine, YouTubeEngineConfig
from app.platforms.youtube.options import YouTubeOptions, config_schema
from app.schemas.config_schema import PlatformConfigSchema
from app.schemas.record import SocialMentionRecord
from app.schemas.scraping import ScrapeJobRequest

_log = get_logger("youtube.adapter")


def _headless(options: YouTubeOptions) -> bool:
    """Request option first, then youtube_headless, then browser_headless."""
    if options.headless is not None:
        return options.headless
    if settings.youtube_headless is not None:
        return settings.youtube_headless
    return settings.browser_headless


def _transcripts_found(videos: list[dict[str, Any]]) -> int:
    return sum(1 for v in videos if (v.get("transcript") or {}).get("available"))


class YouTubeAdapter(PlatformAdapter):
    name = "youtube"

    def config_schema(self) -> PlatformConfigSchema:
        return config_schema()

    def validate_options(self, raw: dict[str, Any]) -> YouTubeOptions:
        return YouTubeOptions(**(raw or {}))

    async def scrape(
        self, request: ScrapeJobRequest, options: YouTubeOptions, run_id: str
    ) -> ScrapeResult:
        query = parsing.build_search_query(
            request.search.product,
            request.search.brand,
            request.search.keywords,
        )
        # No cap unless one is configured: the date range bounds the search.
        max_videos = options.max_videos or settings.youtube_max_videos
        cfg = self._engine_config(query, request, options, max_videos=max_videos)
        engine = YouTubeEngine(cfg)
        videos = await engine.run()

        for v in videos:
            v["_linked_product"] = None

        return ScrapeResult(
            raw_products=videos,
            warnings=engine.warnings,
            run_meta={
                "mode": engine.mode,
                "query": query,
                "videos_fetched": len(videos),
                "comments_fetched": engine.total_comments_fetched,
                "transcripts_fetched": _transcripts_found(videos),
                "api_calls": engine.api_calls,
            },
        )

    def to_records(
        self, result: ScrapeResult, request: ScrapeJobRequest, run_id: str
    ) -> list[SocialMentionRecord]:
        records: list[SocialMentionRecord] = []
        for video in result.raw_products:
            linked = video.get("_linked_product")
            records.extend(mapper.build_records(video, request, run_id, linked_product=linked))
        return records

    async def scrape_for_products(
        self,
        linked_products: list[dict[str, Any]],
        request: ScrapeJobRequest,
        run_id: str,
        *,
        http_get=None,
    ) -> tuple[list[SocialMentionRecord], dict[str, Any], list[str]]:
        """Fetch YouTube videos and comments for each scraped e-commerce product.

        Uses YouTube Data API v3 when ``settings.youtube_api_key`` is set, and
        automatically falls back to Playwright browser scraping when it is empty.
        Failures are captured in ``meta`` and ``warnings`` so the primary
        e-commerce scrape result is never lost.
        """
        raw_opts = request.platform_options.get("youtube") if request.platform_options else {}
        options = self.validate_options(raw_opts or {})

        max_videos = options.max_videos or settings.youtube_max_videos
        all_records: list[SocialMentionRecord] = []
        warnings: list[str] = []
        seen_queries: set[str] = set()
        seen_video_ids: set[str] = set()
        total_videos = 0
        total_comments = 0
        total_transcripts = 0
        total_calls = 0
        modes: set[str] = set()
        errors: list[str] = []

        for product in linked_products:
            query = parsing.build_search_query(
                product.get("product_name") or request.search.product,
                product.get("brand") or request.search.brand,
                request.search.keywords,
            )
            if not query or query.lower() in seen_queries:
                continue
            seen_queries.add(query.lower())

            cfg = self._engine_config(query, request, options, max_videos=max_videos)
            engine = YouTubeEngine(cfg, http_get=http_get)
            modes.add(engine.mode)
            try:
                videos = await engine.run()
            except Exception as exc:
                err = f"youtube({query}): {exc}"
                _log.warning("event=youtube_enrichment_error run_id=%s query=%r error=%s", run_id, query, exc)
                errors.append(err)
                warnings.append(err)
                continue

            warnings.extend(engine.warnings)
            total_calls += engine.api_calls

            for video in videos:
                vid = video.get("video_id")
                if not vid or vid in seen_video_ids:
                    continue
                seen_video_ids.add(vid)
                total_videos += 1
                total_comments += len(video.get("comments") or [])
                total_transcripts += _transcripts_found([video])
                all_records.extend(mapper.build_records(video, request, run_id, linked_product=product))

        meta = {
            "status": "completed_with_errors" if errors else "completed",
            "mode": next(iter(modes)) if len(modes) == 1 else sorted(modes),
            "queries": list(seen_queries),
            "videos_fetched": total_videos,
            "comments_fetched": total_comments,
            "transcripts_fetched": total_transcripts,
            "records_built": len(all_records),
            "api_calls": total_calls,
            "errors": errors,
        }
        return all_records, meta, warnings

    def _engine_config(
        self,
        query: str,
        request: ScrapeJobRequest,
        options: YouTubeOptions,
        *,
        max_videos: int | None,
    ) -> YouTubeEngineConfig:
        window_start, window_end = resolve_window(request.scraping_options.date_range)
        return YouTubeEngineConfig(
            search_text=query,
            api_key=settings.youtube_api_key or None,
            base_url=settings.youtube_api_base_url,
            timeout_seconds=settings.youtube_api_timeout_seconds,
            max_videos=max_videos,
            max_comments_per_video=(
                options.max_comments_per_video
                if options.max_comments_per_video is not None
                else settings.youtube_max_comments_per_video
            ),
            order=options.order or settings.youtube_order,
            comment_order=options.comment_order,
            region_code=parsing.infer_region_code(
                request.search.marketplace,
                options.region_code or settings.youtube_region_code,
            ),
            relevance_language=request.search.language,
            published_after=window_start,
            published_before=window_end,
            exclude_keywords=request.filters.exclude_keywords,
            fetch_comments=options.fetch_comments,
            fetch_transcript=(
                options.fetch_transcript
                if options.fetch_transcript is not None
                else settings.youtube_fetch_transcript
            ),
            include_replies=(
                options.include_replies
                if options.include_replies is not None
                else settings.youtube_include_replies
            ),
            max_reply_threads=(
                options.max_reply_threads
                if options.max_reply_threads is not None
                else settings.youtube_max_reply_threads
            ),
            max_replies_per_thread=(
                options.max_replies_per_thread
                if options.max_replies_per_thread is not None
                else settings.youtube_max_replies_per_thread
            ),
            comment_concurrency=settings.youtube_comment_concurrency,
            headless=_headless(options),
            browser_channel=settings.browser_channel,
            chrome_profile_dir=settings.profile_for("youtube"),
            nav_timeout_ms=settings.nav_timeout_ms,
        )
