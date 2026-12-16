import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.orchestrator.job_manager import JobManager
from app.platforms import registry
from datetime import date
from app.platforms.twitter.auth import _start_login_flow
from app.platforms.twitter.analysis import (
    classify_account,
    extract_brand,
    extract_price,
    extract_product_specs,
    product_relevance,
)
from app.platforms.twitter.engine import (
    TwitterEngine,
    _first_visible_locator,
    _merge_engagement_counts,
    _parse_count,
    _profile_counts_from_links,
)
from app.platforms.twitter.mapper import build_records
from app.platforms.twitter.options import TwitterOptions
from app.schemas.scraping import JobStatus, ScrapeJobRequest
from app.storage.local_storage import LocalStorage


def _request() -> ScrapeJobRequest:
    return ScrapeJobRequest.model_validate(
        {
            "platform": "twitter",
            "search": {"product": "smartphone", "marketplace": "https://www.x.com/"},
        }
    )


def test_twitter_is_registered_and_validates_marketplace():
    adapter = registry.get_adapter("twitter")

    assert registry.is_supported("twitter")
    assert adapter.config_schema().platform == "twitter"
    adapter.validate_request(_request())
    assert isinstance(adapter.validate_options({}), TwitterOptions)


@pytest.mark.asyncio
async def test_twitter_job_is_accepted_by_job_manager(monkeypatch):
    class FakeJobRepository:
        async def create(self, *_args):
            return None

        async def mark_status(self, *_args, **_kwargs):
            return None

    manager = JobManager()
    manager.jobs = FakeJobRepository()
    monkeypatch.setattr(JobManager, "_dispatch", staticmethod(lambda _job_id: None))

    response = await manager.create_job(_request())

    assert response.platform.value == "twitter"
    assert response.status is JobStatus.queued


def test_twitter_post_maps_to_social_mention_record():
    request = _request()
    records = build_records(
        [
            {
                "post_id": "123",
                "conversation_id": "123",
                "is_original": True,
                "url": "https://x.com/user/status/123",
                "text": "Great #Phone from @brand",
                "author_handle": "user",
                "author_name": "User",
                "engagement": {"likes": 12},
                "images": ["https://pbs.twimg.com/media/image.jpg"],
            }
        ],
        request,
        "run-1",
    )

    assert len(records) == 1
    assert records[0].source.platform == "twitter"
    assert records[0].source.source_item_id == "123"
    assert records[0].content.hashtags == ["#Phone"]
    assert records[0].metrics.engagement.likes == 12


def test_twitter_defaults_to_1000_follower_threshold_and_all_accessible_replies():
    options = TwitterOptions()

    assert options.influencer_min_followers == 1_000
    assert options.max_comments_per_post == 200
    assert options.filter_unrelated_replies is False
    assert options.collect_commenter_profiles is True


def test_twitter_only_searches_original_posts_and_optionally_quotes():
    engine = TwitterEngine(SimpleNamespace(include_quote_tweets=False))
    original = {
        "post_id": "123",
        "conversation_id": "123",
        "is_original": True,
        "is_quote_tweet": False,
        "is_retweet": False,
        "is_promoted": False,
    }

    assert engine._is_searchable_original(original)
    assert not engine._is_searchable_original({**original, "is_original": False})
    assert not engine._is_searchable_original({**original, "is_retweet": True})
    assert not engine._is_searchable_original({**original, "is_promoted": True})
    assert not engine._is_searchable_original({**original, "is_quote_tweet": True})

    engine.cfg.include_quote_tweets = True
    assert engine._is_searchable_original({**original, "is_quote_tweet": True})


def test_twitter_relevance_includes_media_alt_text_not_comments():
    engine = TwitterEngine(
        SimpleNamespace(
            search_product="Galaxy S24",
            search_brand="Samsung",
            search_category=None,
            search_keywords=[],
            product_aliases=[],
            min_relevance_score=0.75,
            include_reviews=True,
            include_sentiment_analysis=True,
            include_product_specs=True,
            exclude_keywords=[],
            min_price=None,
            max_price=None,
            currency=None,
            require_price=False,
            start_date=date(2025, 1, 1),
            end_date=date(2027, 1, 1),
        )
    )
    post = {
        "post_id": "123",
        "conversation_id": "123",
        "is_original": True,
        "text": "Photo attached",
        "media_alt_texts": ["Samsung Galaxy S24"],
    }

    assert engine._matches_filters(post)
    assert post["matched_product_terms"] == ["Galaxy S24"]


def test_twitter_reply_membership_uses_verified_parent_chain_if_conversation_missing():
    engine = TwitterEngine(SimpleNamespace())
    engine._gql_tweets["child-parent"] = {
        "conversation_id": "root",
        "in_reply_to_status_id": "root",
    }

    assert engine._belongs_to_conversation(
        {"conversation_id": None, "parent_tweet_id": "root"}, "root"
    )
    assert engine._belongs_to_conversation(
        {"conversation_id": None, "parent_tweet_id": "child-parent"}, "root"
    )
    assert not engine._belongs_to_conversation(
        {"conversation_id": "other", "parent_tweet_id": "root"}, "root"
    )


@pytest.mark.asyncio
async def test_twitter_collects_replies_even_when_reported_count_is_zero():
    class FakeArticles:
        def __init__(self):
            self.calls = 0

        @property
        def first(self):
            return self

        async def wait_for(self, **_kwargs):
            return None

        async def count(self):
            return 1

        async def all(self):
            self.calls += 1
            return [object()] if self.calls == 1 else []

    class FakePage:
        def __init__(self):
            self.articles = FakeArticles()

        def locator(self, _selector):
            return self.articles

        async def wait_for_timeout(self, _timeout):
            return None

        async def evaluate(self, _script):
            return None

    engine = TwitterEngine(
        SimpleNamespace(
            nav_timeout_ms=1_000,
            include_sentiment_analysis=True,
            max_comments_per_post=10,
        )
    )
    navigated = []

    async def goto(_page, url, tweet_id):
        navigated.append((url, tweet_id))

    async def flush():
        return None

    async def no_more_replies(_page, _tweet_id):
        return False

    async def extract_reply(_article):
        return {
            "post_id": "456",
            "conversation_id": "123",
            "parent_tweet_id": "123",
            "text": "Actual reply to the post",
            "author_handle": "replier",
        }

    engine._goto_with_retry = goto
    engine._flush_graphql_responses = flush
    engine._load_more_replies = no_more_replies
    engine._extract_post = extract_reply
    page = FakePage()
    comments = await engine._extract_comments(
        page,
        {
            "post_id": "123",
            "conversation_id": "123",
            "url": "https://x.com/user/status/123",
            "engagement": {"comments": 0},
        },
    )

    assert navigated == [("https://x.com/user/status/123", "123")]
    assert [comment["review_id"] for comment in comments] == ["456"]
    assert engine.reply_collection_stats["collected"] == 1


@pytest.mark.asyncio
async def test_twitter_collects_graphql_replies_missing_from_visible_articles(monkeypatch):
    class FakeArticles:
        def __init__(self):
            self.calls = 0

        @property
        def first(self):
            return self

        async def wait_for(self, **_kwargs):
            return None

        async def count(self):
            return 1

        async def all(self):
            self.calls += 1
            return [object()] if self.calls == 1 else []

    class FakePage:
        def __init__(self):
            self.articles = FakeArticles()

        def locator(self, _selector):
            return self.articles

        async def wait_for_timeout(self, _timeout):
            return None

        async def evaluate(self, _script):
            return None

    engine = TwitterEngine(
        SimpleNamespace(
            nav_timeout_ms=1_000,
            include_sentiment_analysis=False,
            max_comments_per_post=10,
            base_url="https://x.com",
        )
    )
    engine._gql_tweets = {
        "456": {
            "conversation_id": "123",
            "in_reply_to_status_id": "123",
            "text": "Direct reply",
            "author_handle": "replier",
            "author_name": "Reply Author",
            "author_followers": 25,
            "author_following_count": 12,
            "engagement": {"likes": 4, "comments": 1, "reposts": 2, "views": 80},
        },
        "789": {
            "conversation_id": "123",
            "in_reply_to_status_id": "456",
            "text": "Nested reply",
            "author_handle": "nested",
        },
        "999": {
            "conversation_id": "999",
            "in_reply_to_status_id": None,
            "text": "Unrelated post",
        },
    }

    async def goto(_page, _url, _tweet_id):
        return None

    async def flush():
        return None

    async def no_more_replies(_page, _tweet_id):
        return False

    async def no_visible_reply(_article):
        return None

    monkeypatch.setattr("app.platforms.twitter.engine.random.uniform", lambda *_args: 0)
    engine._goto_with_retry = goto
    engine._flush_graphql_responses = flush
    engine._load_more_replies = no_more_replies
    engine._extract_post = no_visible_reply

    comments = await engine._extract_comments(
        FakePage(),
        {
            "post_id": "123",
            "conversation_id": "123",
            "url": "https://x.com/user/status/123",
        },
    )

    assert [comment["review_id"] for comment in comments] == ["456", "789"]
    assert comments[0]["parent_id"] == "123"
    assert comments[0]["author_handle"] == "replier"
    assert comments[0]["like_count"] == 4
    assert comments[1]["parent_id"] == "456"
    assert engine.reply_collection_stats["collected"] == 2


def test_twitter_dom_counts_override_zero_graphql_counts():
    assert _merge_engagement_counts(
        {"comments": 3, "likes": 12, "views": 500},
        {"comments": 0, "likes": 0, "views": 600},
    ) == {"comments": 3, "likes": 12, "views": 600}


@pytest.mark.parametrize(
    ("tab", "expected_filter"),
    [("top", "top"), ("latest", "live"), ("media", "media")],
)
def test_twitter_search_tab_is_url_filter_not_query_operator(tab, expected_filter):
    engine = TwitterEngine(
        SimpleNamespace(
            search_tab=tab,
            search_text="samsung OR smartphones OR #samsung",
            base_url="https://x.com",
        )
    )

    url = urlparse(engine._search_url())
    params = parse_qs(url.query)

    assert params["q"] == ["samsung OR smartphones OR #samsung"]
    assert params["f"] == [expected_filter]
    assert "filter:" not in params["q"][0]


def test_twitter_search_query_treats_all_brand_as_no_brand():
    request = ScrapeJobRequest.model_validate(
        {
            "platform": "twitter",
            "search": {
                "product": "washing machine",
                "brand": "all",
                "keywords": ["washine machine"],
                "marketplace": "x.com",
            },
        }
    )

    query = registry.get_adapter("twitter")._query(
        request.search, TwitterOptions()
    )

    assert "all" not in query.casefold()
    assert '"washing machine"' in query


@pytest.mark.asyncio
async def test_twitter_switch_account_clears_existing_session_cookies():
    class FakeContext:
        def __init__(self):
            self.cookies_cleared = False

        async def clear_cookies(self):
            self.cookies_cleared = True

    class FakePage:
        def __init__(self):
            self.urls = []

        async def goto(self, url, **_kwargs):
            self.urls.append(url)

    context = FakeContext()
    page = FakePage()
    login_started = await _start_login_flow(
        page,
        context,
        base_url="https://x.com",
        switch_account=True,
    )

    assert login_started is True
    assert context.cookies_cleared is True
    assert page.urls == ["https://x.com/i/flow/login"]


@pytest.mark.asyncio
async def test_twitter_auth_does_not_report_existing_account_as_new_login(monkeypatch):
    class FakeContext:
        pass

    class FakePage:
        def __init__(self):
            self.urls = []

        async def goto(self, url, **_kwargs):
            self.urls.append(url)

        async def wait_for_timeout(self, _timeout):
            pass

    async def has_cookies(_context, _base_url):
        return True

    async def is_logged(_page, _context):
        return True

    monkeypatch.setattr("app.platforms.twitter.auth.has_auth_cookies", has_cookies)
    monkeypatch.setattr("app.platforms.twitter.auth.is_logged_in", is_logged)
    page = FakePage()

    login_started = await _start_login_flow(
        page,
        FakeContext(),
        base_url="https://x.com",
        switch_account=False,
    )

    assert login_started is False
    assert page.urls == ["https://x.com/home"]


def test_twitter_profile_and_replies_are_mapped_into_record():
    request = _request()
    records = build_records(
        [
            {
                "post_id": "123",
                "conversation_id": "123",
                "is_original": True,
                "text": "Great phone",
                "author_handle": "reviewer",
                "author_name": "Reviewer",
                "author_followers": 1_500,
                "author_following_count": 75,
                "author_posts_count": 900,
                "video_transcripts": [
                    {
                        "media_url": "https://video.twimg.com/video.mp4",
                        "transcript": "The battery lasts all day.",
                        "language": "en",
                        "status": "completed",
                    }
                ],
                "author_profile": {
                    "bio": "Phone reviewer",
                    "following_count": 250,
                    "is_verified": True,
                    "website": "https://example.com",
                    "joined_at": "Joined March 2020",
                    "profile_image_url": "https://pbs.twimg.com/profile_images/avatar.jpg",
                    "location": "London",
                },
                "engagement": {"likes": 10, "comments": 1, "reposts": 2, "views": 300},
                "comments": [
                    {
                        "review_id": "456",
                        "review_text": "Thanks for sharing",
                        "like_count": 4,
                        "posted_at": "2026-12-01T10:00:00Z",
                        "author_handle": "commenter",
                        "author_user_id": "42",
                        "parent_id": "123",
                    },
                    {
                        "review_id": "456",
                        "review_text": "Duplicate copy of the same reply",
                    },
                ],
            }
        ],
        request,
        "run-1",
    )

    record = records[0]
    exported = record.to_mongo()
    assert exported["author"]["follower_count"] == 1_500
    assert exported["author"]["verified"] is True
    assert exported["author"]["username"] == "@reviewer"
    assert exported["author"]["location"] == "London"
    assert exported["author"]["avatar_url"] == "https://pbs.twimg.com/profile_images/avatar.jpg"
    assert exported["author"]["badge"] is None
    assert exported["metrics"]["author_followers"] == 1_500
    assert exported["metrics"]["engagement"] == {
        "likes": 10, "comments": 1, "shares": 2, "views": 300, "reactions": None,
    }
    assert exported["metrics"]["review_count"] == 1
    assert exported["metrics"]["total_reviews"] == 1
    assert len(exported["reviews"]) == 1
    review = exported["reviews"][0]
    assert review["review_id"] == "456"
    assert review["review_text"] == "Thanks for sharing"
    assert review["reviewer_name"] == "@commenter"
    assert review["helpful_count"] == 4
    assert review["posted_date"] == "2026-12-01"
    assert review["rating"] is None
    summary = exported["review_summary"]
    assert summary["total_reviews"] == 1
    assert summary["reviews_in_output"] == 1
    assert summary["top_level_reviews"] == 1
    assert summary["replies"] == 0
    # Nothing outside the agreed schema leaks into the export.
    assert "video_transcripts" not in exported["content"]
    assert "biography" not in exported["author"]


@pytest.mark.parametrize(
    ("text", "product", "brand", "category", "keywords", "expected"),
    [
        ("Bought the iQOO Z10x. The battery is excellent.", "iQOO Z10x", "iQOO", "smartphones", ["battery", "camera", "review"], True),
        ("Best movie review of the year.", "iQOO Z10x", "iQOO", "smartphones", ["battery", "camera", "review"], False),
        ("Samsung QLED 4K television has a great display.", "Smart TVs", "Samsung", "tvs", ["battery", "camera", "review"], True),
        ("Samsung Galaxy S24 looks excellent.", "smartphone", "Samsung", "smartphones", ["Galaxy S24", "review"], True),
        ("Best-Selling Smartphone Brands (2013-2025)", "smartphones", None, "smartphones", [], True),
        ("I bought a new smartphone and the camera is great.", "smartphones", None, "smartphones", [], True),
        ("Bought a new washing machine and it cleans very well.", "washing machine", "all", None, [], True),
        ("This washer has a great spin cycle.", "washing machine", None, "home appliances", [], True),
        ("Laundry machines are on sale this week.", "washing machines", "all", "home appliances", [], True),
        ("Samsung Galaxy S26 Ultra launch news.", "iQOO Z10x", "iQOO", "smartphones", ["battery", "camera", "review"], False),
        ("Battery life is amazing.", "iQOO Z10x", "iQOO", "smartphones", ["battery", "camera", "review"], False),
    ],
)
def test_twitter_product_relevance_rejects_keyword_only_and_unrelated_posts(
    text, product, brand, category, keywords, expected
):
    result = product_relevance(
        text,
        product=product,
        brand=brand,
        category=category,
        keywords=keywords,
        aliases=[],
        minimum_score=0.75,
    )

    assert result["is_relevant"] is expected
    assert result["reason"]


def test_twitter_influencer_classification_needs_more_than_followers():
    ordinary = classify_account(
        display_name="User",
        username="user",
        bio="",
        verified=False,
        follower_count=50_000,
        relevant_post_count=1,
        customer_review_count=0,
        influencer_min_followers=1_000,
    )
    tech_creator = classify_account(
        display_name="Tech User",
        username="techuser",
        bio="Technology and gadget reviews",
        verified=False,
        follower_count=50_000,
        relevant_post_count=2,
        customer_review_count=0,
        influencer_min_followers=1_000,
    )

    assert ordinary["is_influencer"] is False
    assert tech_creator["account_type"] == "Technology Influencer"
    assert tech_creator["is_influencer"] is True


@pytest.mark.asyncio
async def test_twitter_full_author_profiles_only_saved_above_influencer_threshold():
    class FakePage:
        def set_default_navigation_timeout(self, _timeout):
            pass

        async def close(self):
            pass

    class FakeContext:
        async def new_page(self):
            return FakePage()

    engine = TwitterEngine(
        SimpleNamespace(
            nav_timeout_ms=1_000,
            detect_influencer=True,
            scrape_account_details=True,
            collect_author_followers=False,
            include_comments=False,
            max_comments_per_post=0,
            collect_commenter_profiles=False,
            search_brand="Samsung",
            influencer_min_followers=1_000,
            calculate_engagement_rate=False,
            transcribe_videos=False,
            transcription_language=None,
        )
    )

    async def profile_for(_page, handle):
        followers = 1_000 if handle == "at_threshold" else 1_001
        return {"follower_count": followers, "bio": "Technology gadget creator"}

    engine._extract_profile = profile_for
    posts = [
        {"author_handle": "at_threshold", "engagement": {}},
        {"author_handle": "above_threshold", "engagement": {}},
        {"author_handle": "above_threshold", "engagement": {}},
    ]

    await engine._enrich_posts(FakeContext(), posts)

    assert posts[0]["author_profile"]["follower_count"] == 1_000
    assert posts[1]["author_profile"]["follower_count"] == 1_001
    assert posts[1]["author_followers"] is None
    assert posts[1]["account_classification"] == "Technology Influencer"
    assert posts[1]["influencer_details"]["is_influencer"] is True


@pytest.mark.asyncio
async def test_twitter_enrichment_preserves_tweet_counts_when_profile_counts_are_missing():
    class FakePage:
        def set_default_navigation_timeout(self, _timeout):
            pass

        async def close(self):
            pass

    class FakeContext:
        async def new_page(self):
            return FakePage()

    engine = TwitterEngine(
        SimpleNamespace(
            nav_timeout_ms=1_000,
            detect_influencer=False,
            scrape_account_details=True,
            collect_author_followers=True,
            include_comments=False,
            max_comments_per_post=0,
            collect_commenter_profiles=False,
            search_brand=None,
            influencer_min_followers=1_000,
            calculate_engagement_rate=False,
            transcribe_videos=False,
            transcription_language=None,
        )
    )

    async def profile_for(_page, _handle):
        return {"follower_count": None, "following_count": None, "bio": None}

    engine._extract_profile = profile_for
    posts = [
        {
            "author_handle": "phone_user",
            "author_followers": 1_234,
            "author_following_count": 56,
            "author_profile": {"follower_count": 1_234, "following_count": 56},
            "engagement": {},
        }
    ]

    await engine._enrich_posts(FakeContext(), posts)

    assert posts[0]["author_followers"] == 1_234
    assert posts[0]["author_following_count"] == 56
    assert posts[0]["author_profile"]["follower_count"] == 1_234


@pytest.mark.asyncio
async def test_twitter_commenter_profiles_are_cached_case_insensitively(monkeypatch):
    class FakePage:
        def set_default_navigation_timeout(self, _timeout):
            pass

        async def close(self):
            pass

    class FakeContext:
        async def new_page(self):
            return FakePage()

    engine = TwitterEngine(
        SimpleNamespace(
            nav_timeout_ms=1_000,
            include_comments=True,
            collect_commenter_profiles=True,
            transcribe_videos=False,
            detect_influencer=False,
            calculate_engagement_rate=False,
            search_brand=None,
            influencer_min_followers=1_000,
        )
    )
    profile_calls = []

    async def get_comments(_page, post):
        username = "Alice" if post["post_id"] == "1" else "alice"
        return [
            {
                "review_id": f"reply-{post['post_id']}",
                "review_text": "Unrelated reply text",
                "reviewer_name": username,
                "commenter_username": username,
            }
        ]

    async def get_profile(_page, username):
        profile_calls.append(username)
        return {"follower_count": 123, "following_count": 45, "is_verified": False,
                "location": "Pune"}

    engine._extract_comments = get_comments
    engine._extract_profile = get_profile
    monkeypatch.setattr("app.platforms.twitter.engine.random.uniform", lambda *_args: 0)
    posts = [
        {"post_id": "1", "text": "first post", "engagement": {}},
        {"post_id": "2", "text": "second post", "engagement": {}},
    ]

    await engine._enrich_posts(FakeContext(), posts)

    assert profile_calls == ["Alice"]
    assert posts[0]["comments"][0]["author_location"] == "Pune"
    assert posts[1]["comments"][0]["author_location"] == "Pune"


def test_twitter_request_accepts_shared_options_and_output_options():
    request = ScrapeJobRequest.model_validate(
        {
            "platform": "twitter",
            "search": {
                "product": "iQOO Z10x",
                "category": "smartphones",
                "brand": "iQOO",
                "marketplace": "x.com",
            },
            "filters": {"min_relevance_score": 0.75},
            "scraping_options": {
                "include_comments": True,
                "include_commenter_profiles": True,
                "max_comments_per_post": 200,
                "date_range": {"type": "last_1_year", "date_field": "created_at"},
            },
            "platform_options": {
                "twitter": {
                    "search_type": ["keyword", "hashtag", "product"],
                    "collect_tweet_replies": True,
                    "collect_commenter_profiles": True,
                    "influencer_identification": True,
                    "filter_unrelated_tweets": True,
                }
            },
            "output_options": {"formats": ["json", "csv"]},
        }
    )

    assert request.search.category == "smartphones"
    assert request.scraping_options.date_range.date_field == "created_at"
    assert request.output_options.formats == ["json", "csv"]
    assert TwitterOptions(**request.options_for_platform()).collect_commenter_profiles


def _assert_same_shape(actual, template, path="record"):
    """Same keys, same order, at every level of the standard template."""
    if isinstance(template, dict):
        assert isinstance(actual, dict), path
        assert list(actual) == list(template), path
        for key, child in template.items():
            _assert_same_shape(actual[key], child, f"{path}.{key}")
    elif isinstance(template, list):
        assert isinstance(actual, list), path
        for index, item in enumerate(actual):
            _assert_same_shape(item, template[0], f"{path}[{index}]")


def test_twitter_json_export_uses_exact_record_shape_and_replies(tmp_path):
    from app.schemas.record import STANDARD_SOCIAL_RECORD

    records = build_records(
        [
            {
                "post_id": "123",
                "conversation_id": "123",
                "is_original": True,
                "url": "https://x.com/user/status/123",
                "text": "Bought the iQOO Z10x and love the battery.",
                "author_handle": "user",
                "author_name": "User",
                "media": [{"media_type": "image", "url": "https://pbs.twimg.com/media/a.jpg",
                           "thumbnail_url": None}],
                "comments": [
                    {
                        "review_id": "456",
                        "parent_id": "123",
                        "review_text": "Same experience here.",
                        "author_handle": "fan",
                    }
                ],
            }
        ],
        _request(),
        "run-1",
    )
    paths = LocalStorage(str(tmp_path)).export_records(
        "twitter",
        "run-1",
        records,
        label="iQOO Z10x",
        output_options={"formats": ["json", "csv", "excel"]},
    )

    assert set(paths) == {"json", "excel", "csv"}
    exported_path = Path(paths["json"])
    assert exported_path.parent == tmp_path / "twitter"
    exported = json.loads(exported_path.read_text(encoding="utf-8"))[0]
    _assert_same_shape(exported, STANDARD_SOCIAL_RECORD)
    assert exported["content"]["media"] == [
        {"media_type": "image", "url": "https://pbs.twimg.com/media/a.jpg"}
    ]
    assert exported["content"]["content_type"] == "image"
    assert exported["content"]["title"] is None
    assert exported["commercial"]["price"]["selling_price"] == {"amount": None, "currency": None}
    assert exported["metrics"]["rating"] == {"value": None, "scale_min": None, "scale_max": None}
    assert exported["reviews"][0]["review_id"] == "456"
    assert exported["reviews"][0]["reviewer_name"] == "@fan"
    assert exported["review_summary"]["top_level_reviews"] == 1


def test_twitter_mapper_drops_reply_posts_and_deduplicates_embedded_comments():
    request = _request()
    records = build_records(
        [
            {
                "post_id": "reply",
                "conversation_id": "parent",
                "is_original": False,
                "text": "smartphone in this reply",
            },
            {
                "post_id": "parent",
                "conversation_id": "parent",
                "is_original": True,
                "text": "Original smartphone post",
                "comments": [
                    {"review_id": "reply", "review_text": "A reply"},
                    {"review_id": "reply", "review_text": "Duplicate"},
                    {"review_id": "parent", "review_text": "Parent is not a review"},
                ],
            },
        ],
        request,
        "run-1",
    )

    assert len(records) == 1
    assert records[0].source.source_item_id == "parent"
    assert [review["review_id"] for review in records[0].reviews] == ["reply"]


def test_twitter_requested_export_failure_is_reported(tmp_path, monkeypatch):
    def fail_csv(_path, _records, **_kwargs):
        raise OSError("disk unavailable")

    monkeypatch.setattr(LocalStorage, "_write_csv", staticmethod(fail_csv))

    with pytest.raises(OSError, match="disk unavailable"):
        LocalStorage(str(tmp_path)).export_records(
            "amazon",
            "run-1",
            [],
            output_options={"formats": ["csv"]},
        )


@pytest.mark.parametrize(
    ("value", "expected"),
    [("1,234 followers", 1_234), ("1.2K followers", 1_200), ("unknown", None)],
)
def test_twitter_profile_follower_count_parsing(value, expected):
    assert _parse_count(value) == expected


def test_twitter_profile_counts_supports_verified_followers_route():
    counts = _profile_counts_from_links(
        [
            {
                "path": "/Phone_User/verified_followers",
                "text": "Followers",
                "label": "1.2K followers",
            },
            {"path": "/phone_user/following", "text": "931 Following", "label": ""},
            {"path": "/phone_user", "text": "4,567 Posts", "label": ""},
        ],
        "phone_user",
    )

    assert counts == {
        "follower_count": 1_200,
        "following_count": 931,
        "posts_count": 4_567,
    }


@pytest.mark.asyncio
async def test_twitter_article_locator_falls_back_when_test_id_is_missing():
    class FakeLocator:
        def __init__(self, selector: str, visible: bool):
            self.selector = selector
            self.visible = visible

        @property
        def first(self):
            return self

        async def wait_for(self, state: str, timeout: int):
            if not self.visible:
                raise PlaywrightTimeoutError("not visible")

        async def count(self):
            return 1 if self.visible else 0

    class FakePage:
        def locator(self, selector: str):
            # Real Playwright evaluates a comma-joined selector as logical OR
            # against the DOM, so the combined wait_for succeeds whenever any
            # one of the joined selectors would match -- here, "article".
            visible = "article" in selector.split(", ")
            return FakeLocator(selector, visible=visible)

    locator = await _first_visible_locator(
        FakePage(), ("article[data-testid='tweet']", "article"), timeout_ms=1
    )

    assert locator is not None
    assert locator.selector == "article"


@pytest.mark.asyncio
async def test_twitter_post_extraction_uses_main_author_in_quoted_post():
    class FakeLocator:
        def __init__(self, elements):
            self.elements = elements

        @property
        def first(self):
            return FakeLocator(self.elements[:1])

        async def wait_for(self, **_kwargs):
            pass

        async def inner_text(self, **_kwargs):
            if len(self.elements) > 1:
                raise RuntimeError("strict mode violation: multiple matching elements")
            return self.elements[0]["text"]

        async def count(self):
            return len(self.elements)

        async def all(self):
            return [FakeLocator([element]) for element in self.elements]

        async def get_attribute(self, name):
            return self.elements[0].get(name)

        async def evaluate_all(self, _script):
            return []

        def locator(self, selector):
            if selector == "time" and self.elements[0].get("has_time"):
                return FakeLocator([{}])
            return FakeLocator([])

    class FakeArticle:
        async def evaluate(self, _script):
            return {"group": None, "parts": ["1,234 views"]}

        def locator(self, selector):
            if selector in ("[data-testid='tweetText']", "div[lang]"):
                return FakeLocator([{"text": "Samsung smartphone review"}])
            if selector == "a[href*='/status/']":
                return FakeLocator(
                    [
                        {"href": "/quoted_user/status/77"},
                        {"href": "/main_user/status/123", "has_time": True},
                    ]
                )
            if selector == "[data-testid='User-Name']":
                return FakeLocator(
                    [
                        {"text": "Main Author\n@main_user"},
                        {"text": "Quoted Author\n@quoted_user"},
                    ]
                )
            if selector == "time":
                return FakeLocator([{"datetime": "2026-12-07T10:00:00Z"}])
            return FakeLocator([])

    engine = TwitterEngine(
        SimpleNamespace(
            base_url="https://x.com",
            include_images=False,
            include_videos=False,
            include_engagement=True,
            include_product_urls=False,
        )
    )
    engine._gql_users["main_user"] = {
        "follower_count": 10_000,
        "following_count": 450,
        "posts_count": 1_200,
    }
    engine._gql_tweets["123"] = {
        "engagement": {"likes": 123, "views": 9_876_543},
        "author_followers": 10_000,
        "author_following_count": 450,
        "author_posts_count": 1_200,
        "in_reply_to_status_id": "99",
    }

    post = await engine._extract_post(FakeArticle())

    assert post["author_name"] == "Main Author"
    assert post["author_handle"] == "main_user"
    assert post["post_id"] == "123"
    assert post["engagement"]["likes"] == 123
    assert post["engagement"]["views"] == 9_876_543
    assert post["author_followers"] == 10_000
    assert post["author_following_count"] == 450
    assert post["author_posts_count"] == 1_200
    assert post["parent_tweet_id"] == "99"


@pytest.mark.asyncio
async def test_twitter_dom_engagement_scopes_view_count_to_current_tweet():
    class FakeArticle:
        async def evaluate(self, script):
            assert "el.closest('article') === root" in script
            return {"group": None, "parts": ["1,234 views. View post analytics", "8 Likes. Like"]}

    metrics, complete = await TwitterEngine._engagement(FakeArticle())

    assert metrics == {"views": 1234, "likes": 8}
    assert complete is False


@pytest.mark.asyncio
async def test_twitter_dom_engagement_reads_exact_action_bar_label():
    class FakeArticle:
        async def evaluate(self, _script):
            return {
                "group": "12 replies, 1,530 reposts, 45210 likes, 98 bookmarks, 2104577 views",
                "parts": ["12 Replies. Reply", "1.5K reposts. Repost"],
            }

    metrics, complete = await TwitterEngine._engagement(FakeArticle())

    assert complete is True
    assert metrics == {
        "comments": 12, "reposts": 1_530, "likes": 45_210,
        "bookmarks": 98, "views": 2_104_577,
    }


@pytest.mark.asyncio
async def test_twitter_action_bar_omits_zero_metrics():
    class FakeArticle:
        async def evaluate(self, _script):
            return {"group": "3 likes, 40 views", "parts": []}

    metrics, complete = await TwitterEngine._engagement(FakeArticle())

    assert complete is True
    assert metrics == {"likes": 3, "views": 40, "comments": 0, "reposts": 0, "bookmarks": 0}


def test_twitter_complete_dom_counts_win_over_stale_graphql():
    assert _merge_engagement_counts(
        {"comments": 4, "reposts": 10, "likes": 50, "bookmarks": 0, "views": 900},
        {"comments": 2, "reposts": 8, "likes": 41, "views": 700, "quotes": 3},
        dom_is_complete=True,
    ) == {"comments": 4, "reposts": 10, "likes": 50, "bookmarks": 0, "views": 900, "quotes": 3}


def test_twitter_extracts_brand_price_and_specs():
    text = (
        "Motorola QLED Smart Google TV\n"
        "32 inch tv price 14,099\n"
        "839 Reviews in Flipkart\n"
        "Sound 40W\n"
        "2026 Edition"
    )
    assert extract_brand(text) == "Motorola"
    price = extract_price(text)
    assert price == {"amount": 14099.0, "currency": "INR", "raw": "price 14,099"}
    specs = extract_product_specs(text)
    assert specs["display_size"] == "32 inch"
    assert specs["panel_type"] == "QLED"
    assert specs["operating_system"] == "Google TV"
    assert specs["audio"] == "40W"
    assert specs["edition"] == "2026 Edition"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Power bank for R$ 199,90",
            {"amount": 199.9, "currency": "BRL", "raw": "R$ 199,90"},
        ),
        (
            "Oferta R$ 1.999,90",
            {"amount": 1999.9, "currency": "BRL", "raw": "R$ 1.999,90"},
        ),
        (
            "Phone for $1,299.99",
            {"amount": 1299.99, "currency": "USD", "raw": "$1,299.99"},
        ),
    ],
)
def test_twitter_price_parsing_respects_brl_decimal_separators(text, expected):
    assert extract_price(text) == expected


def test_twitter_price_filter_and_specs_mapping():
    engine = TwitterEngine(
        SimpleNamespace(
            search_product="Smart TV",
            search_brand="Motorola",
            search_category="tvs",
            search_keywords=["QLED"],
            product_aliases=[],
            min_relevance_score=0.75,
            exclude_keywords=[],
            include_reviews=True,
            include_sentiment_analysis=True,
            include_product_specs=True,
            filter_unrelated_tweets=True,
            min_price=10_000.0,
            max_price=20_000.0,
            currency="INR",
            require_price=True,
            start_date=date(2025, 1, 1),
            end_date=date(2027, 1, 1),
        )
    )
    post_ok = {
        "post_id": "100",
        "conversation_id": "100",
        "is_original": True,
        "text": "Motorola QLED Smart TV 32 inch ₹14,099 great display",
        "published_at": "2026-12-01T10:00:00Z",
    }
    post_too_expensive = {
        "post_id": "101",
        "conversation_id": "101",
        "is_original": True,
        "text": "Motorola QLED Smart TV 55 inch ₹45,000 great display",
        "published_at": "2026-12-01T10:00:00Z",
    }
    post_no_price = {
        "post_id": "102",
        "conversation_id": "102",
        "is_original": True,
        "text": "Motorola QLED Smart TV 32 inch review",
        "published_at": "2026-12-01T10:00:00Z",
    }

    assert engine._matches_filters(post_ok) is True
    assert post_ok["brand"] == "Motorola"
    assert post_ok["price"]["amount"] == 14099.0
    assert post_ok["specifications"]["display_size"] == "32 inch"
    assert engine._matches_filters(post_too_expensive) is False
    assert engine._matches_filters(post_no_price) is False

    records = build_records([post_ok], _request(), "run-specs")
    rec = records[0]
    assert rec.entities.brands[0].brand_name == "Motorola"
    assert rec.commercial.price.selling_price.amount == 14099.0
    assert rec.commercial.price.selling_price.currency == "INR"
    assert rec.product_attributes.specifications["panel_type"] == "QLED"


def test_twitter_graphql_ingestion_captures_mp4_and_expanded_urls():
    engine = TwitterEngine(SimpleNamespace(base_url="https://x.com"))
    payload = {
        "__typename": "Tweet",
        "rest_id": "999",
        "core": {
            "user_results": {
                "result": {
                    "__typename": "User",
                    "rest_id": "u1",
                    "is_blue_verified": True,
                    "legacy": {
                        "screen_name": "techdeals",
                        "name": "Tech Deals",
                        "description": "Best smartphone & TV tech deals",
                        "followers_count": 25000,
                        "friends_count": 120,
                        "statuses_count": 900,
                        "created_at": "Mon Jan 01 12:00:00 +0000 2024",
                    },
                }
            }
        },
        "views": {"count": "12345"},
        "legacy": {
            "full_text": "Samsung 4K TV deal https://t.co/abc",
            "created_at": "Sun Dec 07 06:00:00 +0000 2026",
            "favorite_count": 42,
            "reply_count": 5,
            "in_reply_to_status_id_str": "888",
            "retweet_count": 8,
            "quote_count": 1,
            "entities": {
                "urls": [
                    {
                        "url": "https://t.co/abc",
                        "expanded_url": "https://www.amazon.in/dp/B0EXAMPLE",
                    }
                ]
            },
            "extended_entities": {
                "media": [
                    {
                        "type": "video",
                        "media_url_https": "https://pbs.twimg.com/ext_tw_video_thumb/1.jpg",
                        "video_info": {
                            "variants": [
                                {"content_type": "video/mp4", "bitrate": 832000, "url": "https://video.twimg.com/low.mp4"},
                                {"content_type": "video/mp4", "bitrate": 2176000, "url": "https://video.twimg.com/high.mp4"},
                            ]
                        },
                    }
                ]
            },
        },
    }
    engine._ingest_graphql_node(payload)

    tweet = engine._gql_tweets["999"]
    assert tweet["videos"] == ["https://video.twimg.com/high.mp4"]
    assert tweet["product_urls"] == ["https://www.amazon.in/dp/B0EXAMPLE"]
    assert tweet["engagement"]["views"] == 12345
    assert tweet["published_at"] == "2026-12-07T06:00:00+00:00"
    assert engine._gql_users["techdeals"]["follower_count"] == 25000
    assert engine._gql_users["techdeals"]["following_count"] == 120
    assert tweet["author_following_count"] == 120
    assert tweet["author_posts_count"] == 900
    assert tweet["in_reply_to_status_id"] == "888"

    partial_payload = {
        "__typename": "Tweet",
        "rest_id": "999",
        "legacy": {"full_text": "Samsung 4K TV deal"},
    }
    engine._ingest_graphql_node(partial_payload)
    assert engine._gql_tweets["999"]["engagement"]["views"] == 12345


@pytest.mark.asyncio
async def test_twitter_reply_collection_keeps_all_accessible_replies_with_engagement(
    monkeypatch,
):
    class FakeLocator:
        async def wait_for(self, **_kwargs):
            pass

    class FakeArticles:
        first = FakeLocator()

        async def count(self):
            return 1

        async def all(self):
            return [*range(205), *range(20)]

    class FakePage:
        def locator(self, _selector):
            return FakeArticles()

        async def goto(self, _url, **_kwargs):
            pass

        async def wait_for_timeout(self, _milliseconds):
            pass

        async def evaluate(self, _script):
            pass

    engine = TwitterEngine(
        SimpleNamespace(
            nav_timeout_ms=1_000,
            include_comments=True,
            max_comments_per_post=0,
            search_product="smartphone",
            search_brand=None,
            search_category=None,
            search_keywords=[],
            product_aliases=[],
            min_relevance_score=0.75,
            filter_unrelated_replies=False,
            exclude_keywords=[],
            include_sentiment_analysis=True,
            include_reviews=True,
        )
    )

    async def fake_extract_post(article):
        return {
            "post_id": str(article + 1000),
            "conversation_id": "other" if article == 0 else "123",
            "text": f"Unrelated reply {article}",
            "url": f"https://x.com/user/status/{article + 1000}",
            "author_name": "Reply author",
            "author_handle": f"user{article}",
            "author_url": f"https://x.com/user{article}",
            "author_followers": 30,
            "author_following_count": 12,
            "author_posts_count": 50,
            "published_at": None,
            "parent_tweet_id": "parent-from-x",
            "engagement": {
                "likes": article + 1,
                "comments": 2,
                "views": article + 100,
            },
        }

    monkeypatch.setattr(engine, "_extract_post", fake_extract_post)
    monkeypatch.setattr(
        "app.platforms.twitter.engine.product_relevance",
        lambda *_args, **_kwargs: pytest.fail("comments must not be relevance-filtered"),
    )
    monkeypatch.setattr(
        "app.platforms.twitter.engine.settings.twitter_min_delay_seconds", 0
    )
    monkeypatch.setattr(
        "app.platforms.twitter.engine.settings.twitter_max_delay_seconds", 0
    )
    monkeypatch.setattr("app.platforms.twitter.engine.random.uniform", lambda *_args: 0)

    replies = await engine._extract_comments(
        FakePage(),
        {"post_id": "123", "conversation_id": "123", "url": "https://x.com/post/123"},
    )

    assert len(replies) == 204
    assert replies[0]["like_count"] == 2
    assert replies[0]["author_handle"] == "user1"
    assert replies[0]["parent_id"] == "parent-from-x"
    assert engine.reply_collection_stats["collected"] == 204
    assert engine.reply_collection_stats["conversation_mismatch"] == 1


@pytest.mark.asyncio
async def test_twitter_video_transcripts_are_attached_and_counted(monkeypatch):
    """Video transcription is shared with Instagram (app.platforms.transcription,
    called from TwitterAdapter.scrape after engine.run()), not done inside
    TwitterEngine itself."""
    from app.core.config import settings
    from app.platforms import transcription

    async def fake_transcribe(_client, _url, language=None, *, platform):
        return {
            "status": "completed",
            "text": "Hello from the video",
            "language_code": language or "en",
            "language_probability": 0.99,
            "duration_seconds": 5.0,
        }

    monkeypatch.setattr(transcription, "transcribe_video", fake_transcribe)
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")

    post = {
        "post_id": "123",
        "text": "Video post",
        "videos": ["https://video.twimg.com/video.mp4"],
        "engagement": {},
    }

    stats = await transcription.transcribe_posts([post], language=None, platform="twitter")

    assert post["transcripts"][0]["text"] == "Hello from the video"
    assert post["transcripts"][0]["video_index"] == 0
    assert stats["videos"] == 1 and stats["completed"] == 1
    assert stats["failed"] == 0 and stats["skipped"] == 0


def test_twitter_graphql_reads_current_user_shape_and_repost_counts():
    engine = TwitterEngine(SimpleNamespace(base_url="https://x.com"))
    engine._ingest_graphql_node({
        "__typename": "Tweet",
        "rest_id": "555",
        "core": {"user_results": {"result": {
            "__typename": "User",
            "rest_id": "u9",
            "core": {"screen_name": "newshape", "name": "New Shape"},
            "avatar": {"image_url": "https://pbs.twimg.com/profile_images/x_normal.jpg"},
            "location": {"location": "Mumbai"},
            "is_blue_verified": True,
            "relationship_counts": {"followers": 171_204, "following": 10},
            "tweet_counts": {"tweets": 900},
            "profile_bio": {"description": "Tech creator"},
        }}},
        "views": {"count": "35228", "state": "EnabledWithCount"},
        "legacy": {
            "full_text": "smartphone post",
            "conversation_id_str": "555",
            "favorite_count": 563,
            "reply_count": 121,
            "retweet_count": 40,
            "quote_count": 7,
            "bookmark_count": 3,
            "conversation_control": {"policy": "Community"},
        },
    })

    tweet = engine._gql_tweets["555"]
    assert tweet["author_handle"] == "newshape"
    assert tweet["author_name"] == "New Shape"
    assert tweet["author_followers"] == 171_204
    assert tweet["comments_disabled"] is True
    assert tweet["engagement"] == {
        "likes": 563, "comments": 121, "reposts": 47, "quotes": 7,
        "views": 35_228, "bookmarks": 3,
    }
    user = engine._gql_users["newshape"]
    assert user["location"] == "Mumbai"
    assert user["follower_count"] == 171_204
    assert user["following_count"] == 10
    assert user["posts_count"] == 900
    assert user["bio"] == "Tech creator"
    assert user["is_verified"] is True
    assert user["profile_image_url"] == "https://pbs.twimg.com/profile_images/x_400x400.jpg"


def test_twitter_reply_text_drops_hidden_mention_prefix_only():
    from app.platforms.twitter.engine import _visible_reply_text

    assert _visible_reply_text("@AHSANKHARBAI Absolutely yes", [14, 28]) == "Absolutely yes"
    assert _visible_reply_text("@a @b_c nice phone", [8, 18]) == "nice phone"
    # A range that would cut real words is ignored.
    assert _visible_reply_text("Great phone indeed", [6, 18]) == "Great phone indeed"
    assert _visible_reply_text("@a hi", None) == "@a hi"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sort_by", "include_comments", "search_tab", "expected"),
    [
        ("newest", True, "auto", "top"),       # comments wanted: posts with replies
        ("newest", False, "auto", "latest"),   # no comments: newest posts are fine
        ("relevance", True, "auto", "top"),
        ("newest", True, "latest", "latest"),  # explicit choice is honoured
    ],
)
async def test_twitter_auto_tab_prefers_top_when_comments_requested(
    monkeypatch, sort_by, include_comments, search_tab, expected
):
    captured = {}

    class FakeEngine:
        def __init__(self, cfg):
            captured["tab"] = cfg.search_tab
            self.warnings = []
            self.relevance_stats = self.reply_collection_stats = {}
            self.video_transcription_stats = {}

        async def run(self):
            return []

    monkeypatch.setattr("app.platforms.twitter.adapter.TwitterEngine", FakeEngine)
    request = ScrapeJobRequest.model_validate({
        "platform": "twitter",
        "search": {"product": "smartphone", "marketplace": "x.com"},
        "scraping_options": {"sort_by": sort_by, "include_comments": include_comments},
    })
    adapter = registry.get_adapter("twitter")
    options = adapter.validate_options({"search_tab": search_tab})
    await adapter.scrape(request, options, run_id="run-tab")

    assert captured["tab"] == expected


def test_twitter_excel_export_has_standard_columns_and_reviews_sheet(tmp_path):
    from openpyxl import load_workbook

    records = build_records(
        [{
            "post_id": "123", "conversation_id": "123", "is_original": True,
            "text": "smartphone post", "author_handle": "user",
            "engagement": {"likes": 5, "comments": 2, "reposts": 1, "views": 90},
            # review_ids are numerically larger than post_id "123": X ids grow
            # with time, so _reviews() treats a numerically-smaller "reply"
            # as predating (and therefore not really replying to) the post
            # and drops it as an ad artifact -- see mapper._reviews's docstring.
            "comments": [
                {"review_id": "1001", "review_text": "first", "author_handle": "a", "parent_id": "123"},
                {"review_id": "1002", "review_text": "second", "author_handle": "b", "parent_id": "123"},
            ],
        }],
        _request(),
        "run-xl",
    )
    paths = LocalStorage(str(tmp_path)).export_records(
        "twitter", "run-xl", records, label="smartphone",
        output_options={"formats": ["json", "excel"]},
    )

    assert set(paths) == {"json", "excel"}
    wb = load_workbook(paths["excel"])
    header = [c.value for c in next(wb["records"].iter_rows(max_row=1))]
    assert "metrics.engagement.shares" in header
    assert "author.avatar_url" in header
    assert "reviews" not in header
    reviews = list(wb["reviews"].iter_rows(values_only=True))
    assert reviews[0][:4] == ("record_id", "source_item_id", "source_url", "reviewer_name")
    assert [row[3] for row in reviews[1:]] == ["@a", "@b"]
    assert [row[1] for row in reviews[1:]] == ["123", "123"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Just got the new iPhone 17, the camera is insane", True),
        ("Which Android phone should I buy under 20k?", True),
        ("My old handset finally gave up", True),
        ("Watching a movie tonight", False),
        ("Great weather for a walk", False),
    ],
)
def test_twitter_configured_synonyms_count_as_product_matches(text, expected):
    result = product_relevance(
        text,
        product="smartphone",
        brand=None,
        category="mobile phones",
        keywords=["smartphone review", "phone battery", "phone camera"],
        aliases=["mobile phone", "cell phone", "Android phone", "iPhone", "handset"],
        minimum_score=0.75,
    )
    assert result["is_relevant"] is expected
