from __future__ import annotations

import re

from app.core.config import settings
from app.core.periods import resolve_window
from app.platforms import transcription
from app.platforms.base import PlatformAdapter, ScrapeResult
from app.platforms.twitter import mapper
from app.platforms.twitter.analysis import normalize_brand
from app.platforms.twitter.engine import (
    TwitterEngine,
    TwitterEngineConfig,
    resolve_video_files,
)
from app.platforms.twitter.options import (
    TwitterOptions,
    TwitterSearchTab,
    config_schema,
    resolve_marketplace,
)
from app.schemas.config_schema import PlatformConfigSchema
from app.schemas.record import SocialMentionRecord
from app.schemas.scraping import ScrapeJobRequest


class TwitterAdapter(PlatformAdapter):
    name = "twitter"

    def config_schema(self) -> PlatformConfigSchema:
        return config_schema()

    def validate_options(self, raw: dict) -> TwitterOptions:
        return TwitterOptions(**(raw or {}))

    def validate_request(self, request: ScrapeJobRequest) -> None:
        resolve_marketplace(request.search.marketplace)

    @staticmethod
    def _query(search, options: TwitterOptions) -> str:
        terms: list[str] = []
        if {"product", "keyword"} & set(options.search_type):
            terms.extend(
                [
                    search.product,
                    normalize_brand(search.brand) or "",
                    search.category or "",
                ]
            )
            terms.extend(search.keywords)
        terms.extend([*options.product_aliases, *options.synonyms])
        if "hashtag" in options.search_type:
            for term in [
                search.product,
                *search.keywords,
                *options.product_aliases,
                *options.synonyms,
            ]:
                tag = re.sub(r"[\W_]+", "", term, flags=re.UNICODE)
                if tag:
                    terms.append(f"#{tag}")

        unique_terms: list[str] = []
        seen: set[str] = set()
        for term in terms:
            cleaned = term.strip()
            if cleaned and cleaned.casefold() not in seen:
                seen.add(cleaned.casefold())
                unique_terms.append(cleaned)
        query = " OR ".join(
            f'"{term.replace(chr(34), "")}"' if " " in term else term
            for term in unique_terms
        )
        if options.target_accounts:
            accounts = " OR ".join(f"from:{account}" for account in options.target_accounts)
            query = f"({query}) ({accounts})" if query else f"({accounts})"
        return query

    async def scrape(
        self, request: ScrapeJobRequest, options: TwitterOptions, run_id: str
    ) -> ScrapeResult:
        search = request.search
        search_text = self._query(search, options)
        start_date, end_date = resolve_window(request.scraping_options.date_range)
        scraping_options = request.scraping_options
        include_comments = (
            scraping_options.include_comments
            if scraping_options.include_comments is not None
            else (
                options.collect_tweet_replies
                if options.collect_tweet_replies is not None
                else options.include_comments
            )
        )
        tab = options.search_tab
        if tab is TwitterSearchTab.auto:
            sort_choice = options.review_sort or request.scraping_options.sort_by.value
            wants_newest = sort_choice in {"recent", "newest"}
            # X's "Latest" tab returns posts from the last few minutes, which
            # have no replies yet; when comments are requested, "Top" returns
            # posts that actually have a conversation. An explicit
            # search_tab="latest" is still honoured.
            tab = (
                TwitterSearchTab.latest
                if wants_newest and not include_comments
                else TwitterSearchTab.top
            )
        max_comments = (
            scraping_options.max_comments_per_post
            if scraping_options.max_comments_per_post is not None
            else options.max_comments_per_post
        )
        scrape_profiles = (
            scraping_options.include_author_profiles
            if scraping_options.include_author_profiles is not None
            else options.scrape_account_details
        )
        collect_commenter_profiles = (
            scraping_options.include_commenter_profiles
            if scraping_options.include_commenter_profiles is not None
            else options.collect_commenter_profiles
        )
        detect_influencer = (
            scraping_options.include_influencer_details
            if scraping_options.include_influencer_details is not None
            else (
                options.influencer_identification
                if options.influencer_identification is not None
                else options.detect_influencer
            )
        )
        include_engagement = (
            scraping_options.include_engagement_metrics
            if scraping_options.include_engagement_metrics is not None
            else options.include_engagement
        )
        include_sentiment = (
            scraping_options.include_sentiment_analysis
            if scraping_options.include_sentiment_analysis is not None
            else options.perform_sentiment_analysis
        )
        include_reviews = (
            scraping_options.include_reviews
            if scraping_options.include_reviews is not None
            else True
        )
        output = request.output_options
        # remove_duplicates / output_options.remove_duplicate_posts are not
        # passed on: the engine always keeps one record per tweet ID (the
        # record's key), so neither value changes the result.
        min_relevance_score = (
            request.filters.min_relevance_score
            if request.filters.min_relevance_score is not None
            else 0.75
        )
        engine = TwitterEngine(
            TwitterEngineConfig(
                job_id=run_id,
                search_text=search_text,
                search_product=search.product,
                search_brand=normalize_brand(search.brand),
                search_category=search.category,
                search_keywords=search.keywords,
                product_aliases=[*options.product_aliases, *options.synonyms],
                min_relevance_score=min_relevance_score,
                max_products=request.scraping_options.max_products,
                max_pages=request.scraping_options.max_pages,
                search_tab=tab.value,
                start_date=start_date,
                end_date=end_date,
                exclude_keywords=request.filters.exclude_keywords,
                include_images=options.include_images,
                include_videos=options.include_videos,
                include_engagement=include_engagement,
                include_product_urls=options.include_product_urls,
                include_comments=include_comments,
                max_comments_per_post=max_comments,
                include_reviews=include_reviews,
                include_sentiment_analysis=include_sentiment,
                filter_unrelated_tweets=options.filter_unrelated_tweets,
                filter_unrelated_replies=options.filter_unrelated_replies,
                collect_commenter_profiles=collect_commenter_profiles,
                collect_author_followers=options.collect_author_followers,
                collect_verified_status=options.collect_verified_status,
                calculate_engagement_rate=options.calculate_engagement_rate,
                detect_influencer=detect_influencer,
                scrape_account_details=scrape_profiles,
                influencer_min_followers=options.influencer_min_followers,
                base_url=settings.twitter_base_url,
                headless=settings.browser_headless,
                browser_channel=settings.browser_channel,
                profile_dir=settings.twitter_profile_dir or settings.profile_for("twitter"),
                nav_timeout_ms=settings.nav_timeout_ms,
                captcha_wait_seconds=settings.captcha_wait_seconds,
                max_retries=settings.twitter_max_retries,
                min_delay_seconds=settings.twitter_min_delay_seconds,
                max_delay_seconds=settings.twitter_max_delay_seconds,
                include_product_specs=options.include_product_specs,
                min_price=float(request.filters.min_price) if request.filters.min_price is not None else None,
                max_price=float(request.filters.max_price) if request.filters.max_price is not None else None,
                currency=request.filters.currency,
                require_price=options.require_price,
                target_accounts=options.target_accounts,
                include_quote_tweets=options.include_quote_tweets,
                run_id=run_id,
            )
        )
        posts = await engine.run()
        if output is not None and not output.preserve_search_result_order:
            posts.sort(
                key=lambda post: (
                    post.get("relevance_score") or 0,
                    post.get("published_at") or "",
                ),
                reverse=True,
            )
        warnings = list(engine.warnings)
        # Posts whose video was only seen as a poster image get the real mp4
        # (needed for media URLs and for transcription).
        video_url_stats = None
        if options.include_videos and posts:
            video_url_stats = await resolve_video_files(posts)
            if video_url_stats["attempted"] and video_url_stats["failed"] == video_url_stats["attempted"]:
                # Every lookup failed: most likely X changed the undocumented
                # embed endpoint (see engine._SYNDICATION_URL).
                warnings.append(
                    f"Could not resolve the video file of {video_url_stats['failed']} X post(s) "
                    "(X's public embed endpoint failed); those videos keep their poster "
                    "image and are not transcribed."
                )
        # After every filter, so only posts that reach the output are sent to
        # ElevenLabs (shared with Instagram: app/platforms/transcription.py).
        transcription_stats = None
        if options.transcribe_videos and posts:
            transcription_stats = await transcription.transcribe_posts(
                posts, language=options.transcription_language, platform="twitter"
            )
            if transcription_stats["stopped_reason"]:
                warnings.append(
                    f"video transcription stopped: {transcription_stats['stopped_reason']}"
                )
            if transcription_stats["failed"]:
                warnings.append(
                    f"video transcription failed for {transcription_stats['failed']} "
                    f"of {transcription_stats['videos']} video(s)"
                )
        if include_comments and posts:
            for post in posts:
                reported = (post.get("engagement") or {}).get("comments") or 0
                if reported and not post.get("comments"):
                    warnings.append(
                        f"X reports {reported} replies on post {post.get('post_id')} "
                        "but did not serve any of them (deleted, hidden by the author, "
                        "or from protected/suspended accounts)."
                    )
            if not any((post.get("engagement") or {}).get("comments") for post in posts):
                warnings.append(
                    "None of the collected posts has any replies on X yet "
                    f"(search tab: {tab.value}); reviews are empty because there is "
                    "nothing to collect."
                )
        return ScrapeResult(
            raw_products=posts,
            warnings=warnings,
            run_meta={
                "requested": {
                    "search_text": search_text,
                    "search_tab": tab.value,
                    "max_products": request.scraping_options.max_products,
                    "max_pages": request.scraping_options.max_pages,
                    "date_range": request.scraping_options.date_range.type.value,
                    "min_relevance_score": min_relevance_score,
                    "max_comments_per_post": max_comments,
                    "transcribe_videos": options.transcribe_videos,
                    "transcription_language": options.transcription_language,
                    "influencer_min_followers": options.influencer_min_followers,
                    "include_product_specs": options.include_product_specs,
                    "min_price": float(request.filters.min_price) if request.filters.min_price is not None else None,
                    "max_price": float(request.filters.max_price) if request.filters.max_price is not None else None,
                    "currency": request.filters.currency,
                },
                "actual": {
                    "posts_collected": len(posts),
                    "comments_collected": sum(len(post.get("comments") or []) for post in posts),
                    "influencer_profiles_collected": sum(
                        1 for post in posts if post.get("author_profile")
                    ),
                    "prices_extracted": sum(1 for post in posts if post.get("price")),
                    "specs_extracted": sum(1 for post in posts if post.get("specifications")),
                    "tweet_relevance": engine.relevance_stats,
                    "reply_collection": engine.reply_collection_stats,
                    "video_transcription": transcription_stats or "not_requested",
                    "search": getattr(engine, "search_stats", {}),
                    "commenter_profiles": getattr(engine, "commenter_profile_stats", {}),
                    "graphql": getattr(engine, "graphql_stats", {}),
                    "video_url_resolution": video_url_stats or "not_requested",
                    "timings_seconds": getattr(engine, "timings", {}),
                },
                "warnings": warnings,
            },
        )

    def to_records(
        self, result: ScrapeResult, request: ScrapeJobRequest, run_id: str
    ) -> list[SocialMentionRecord]:
        return mapper.build_records(result.raw_products, request, run_id)
