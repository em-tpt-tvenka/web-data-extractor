from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.core.config import settings
from pydantic import ValidationError

from app.core.periods import resolve_window
from app.platforms.instagram import mapper, parsing
from app.platforms.instagram.adapter import InstagramAdapter
from app.platforms.instagram.engine import EngineConfig, InstagramEngine
from app.platforms.instagram.options import InstagramOptions
from app.platforms.registry import get_adapter
from app.processing import normalizer
from app.processing.collection_splitter import split_records
from app.schemas.scraping import ScrapeJobRequest

NOW_TS = int(datetime.now(timezone.utc).timestamp()) - 86_400

CAPTION = ("Unboxing the new iPhone 16 Pro! 8GB RAM + 256GB, 6.3\" Super Retina OLED 120Hz, "
           "A18 Pro chip, 48MP + 12MP cameras, 3582 mAh. Price Rs. 1,19,900 "
           "#iphone16 #apple #smartphone #ad @apple https://apple.com/in/iphone-16-pro")

# REST api/v1 shape (post page / hashtag sections / xdt_* connections)
V1_CAROUSEL = {
    "pk": "3456789012345678901", "id": "3456789012345678901_123", "code": "C1abcDEF234",
    "taken_at": NOW_TS, "media_type": 8, "product_type": "carousel_container",
    "caption": {"text": CAPTION}, "like_count": 1520, "comment_count": 3,
    "user": {"pk": "123", "username": "techreviewer", "full_name": "Tech Reviewer", "is_verified": False},
    "carousel_media": [
        {"id": "1_123", "media_type": 1, "carousel_parent_id": "x",
         "image_versions2": {"candidates": [{"url": "https://cdn/img1_small.jpg", "width": 320, "height": 320},
                                            {"url": "https://cdn/img1.jpg", "width": 1080, "height": 1080}]}},
        {"id": "2_123", "media_type": 2, "carousel_parent_id": "x",
         "image_versions2": {"candidates": [{"url": "https://cdn/img2.jpg", "width": 1080, "height": 1080}]},
         "video_versions": [{"url": "https://cdn/vid2.mp4", "width": 720, "height": 1280}]},
    ],
    "usertags": {"in": [{"user": {"username": "apple"}}]},
    "is_paid_partnership": False,
    "preview_comments": [
        {"pk": "c1", "text": "Love it, amazing camera!", "created_at": NOW_TS,
         "user": {"username": "fan1"}, "comment_like_count": 4},
    ],
}

# Older GraphQL shape
GQL_REEL = {
    "__typename": "GraphVideo", "id": "999", "shortcode": "Reel9876543", "is_video": True,
    "product_type": "clips", "taken_at_timestamp": NOW_TS,
    "edge_media_to_caption": {"edges": [{"node": {"text": "iPhone 16 battery test after 1 week #iphone16"}}]},
    "edge_media_preview_like": {"count": 0}, "edge_media_to_parent_comment": {"count": 12, "edges": [
        {"node": {"id": "g1", "text": "Battery is terrible, very disappointed", "created_at": NOW_TS,
                  "owner": {"username": "critic"}, "edge_liked_by": {"count": 2}}}]},
    "video_view_count": 45000, "video_url": "https://cdn/reel.mp4", "display_url": "https://cdn/reel.jpg",
    "owner": {"id": "77", "username": "phonebuzz", "is_verified": True, "edge_followed_by": {"count": 250000}},
}

PROFILE_PAYLOAD = {"data": {"user": {
    "id": "123", "username": "techreviewer", "full_name": "Tech Reviewer", "biography": "Gadget reviews",
    "external_url": "https://linktr.ee/techreviewer", "edge_followed_by": {"count": 54000},
    "edge_follow": {"count": 300}, "is_verified": False, "is_business_account": True,
    "category_name": "Digital creator", "edge_owner_to_timeline_media": {"count": 812},
}}}

COMMENTS_PAYLOAD = {"comments": [
    {"pk": "c2", "text": "Too expensive", "created_at": NOW_TS, "user": {"username": "u2"}},
    {"pk": "c3", "text": "Best phone ever", "created_at": NOW_TS, "user": {"username": "u3"},
     "comment_like_count": 0},
]}


def _request(**opts) -> ScrapeJobRequest:
    return ScrapeJobRequest.model_validate({
        "platform": "instagram",
        "search": {"product": "iPhone 16", "brand": "Apple", "keywords": ["smartphone"],
                   "marketplace": "instagram.com"},
        "filters": {"exclude_keywords": ["giveaway"]},
        "scraping_options": {"max_products": 5, "sort_by": "relevance"},
        "platform_options": {"instagram": opts},
    })


# ── request / options ───────────────────────────────────────────────────────

def test_platform_registered_and_body_validates():
    adapter = get_adapter("instagram")
    req = _request(hashtags=["#iPhone16", "iphone16"], profiles=["@apple"])
    adapter.validate_request(req)
    options = adapter.validate_options(req.options_for_platform())
    assert options.hashtags == ["iPhone16"]          # cleaned + de-duplicated (case-insensitive)
    assert options.profiles == ["apple"]
    assert all(getattr(options, f) for f in (
        "include_product_urls", "include_images", "include_videos", "include_engagement",
        "include_comments", "include_product_specs", "perform_sentiment_analysis",
        "detect_influencer", "remove_duplicates"))
    names = {f.name for f in adapter.config_schema().fields}
    assert {"include_comments", "detect_influencer", "remove_duplicates", "hashtags"} <= names


def test_unknown_option_and_bad_request_rejected():
    with pytest.raises(ValidationError):
        InstagramOptions(not_a_flag=True)
    adapter = InstagramAdapter()
    bad_market = _request().model_copy(update={"search": _request().search.model_copy(
        update={"marketplace": "amazon.in"})})
    with pytest.raises(ValueError):
        adapter.validate_request(bad_market)
    bad_sort = ScrapeJobRequest.model_validate({
        **_request().model_dump(mode="json"), "scraping_options": {"sort_by": "price_asc"}})
    with pytest.raises(ValueError):
        adapter.validate_request(bad_sort)


def test_job_id_prefix_exists():
    from app.core.identifiers import execution_id, record_id
    assert execution_id("instagram").startswith("ig_job_")
    assert record_id("instagram").startswith("ig_mnt_")


# ── parsing ─────────────────────────────────────────────────────────────────

def test_parse_v1_carousel():
    [raw] = list(parsing.iter_media({"items": [V1_CAROUSEL]}))   # children not yielded as posts
    p = parsing.parse_media_item(raw)
    assert p["shortcode"] == "C1abcDEF234" and p["post_id"] == "3456789012345678901"
    assert p["media_type"] == "carousel" and p["source_type"] == "carousel"
    assert p["images"] == ["https://cdn/img1.jpg", "https://cdn/img2.jpg"]
    assert p["videos"] == ["https://cdn/vid2.mp4"]
    assert p["like_count"] == 1520 and p["owner"]["username"] == "techreviewer"
    assert p["tagged_users"] == ["apple"]
    assert [c["text"] for c in p["comments"]] == ["Love it, amazing camera!"]


def test_parse_graphql_reel_keeps_zero_counts():
    p = parsing.parse_media_item(GQL_REEL)
    assert p["source_type"] == "reel" and p["url"].endswith("/reel/Reel9876543/")
    assert p["like_count"] == 0          # a real zero, not "missing"
    assert p["comment_count"] == 12 and p["view_count"] == 45000
    assert p["owner"]["follower_count"] == 250000
    assert p["comments"][0]["username"] == "critic" and p["comments"][0]["like_count"] == 2


def test_profile_and_counts():
    prof = parsing.find_profile(PROFILE_PAYLOAD, "techreviewer")
    assert prof["follower_count"] == 54000 and prof["is_business"]
    assert prof["external_urls"] == ["https://linktr.ee/techreviewer"]
    assert parsing.parse_count("12.5K") == 12500 and parsing.parse_count("1,234") == 1234
    assert parsing.influencer_tier(54000) == "micro" and parsing.influencer_tier(2_000_000) == "mega"


def test_extract_specs_and_price():
    specs = parsing.extract_specs(CAPTION)
    assert specs["ram"] == "8 GB" and specs["storage"] == "256 GB"
    assert specs["battery"] == "3582 mAh" and specs["refresh_rate"] == "120Hz".replace("Hz", " Hz")
    assert specs["camera_mp"] == [48, 12] and specs["display_size"] == "6.3 inch"
    assert specs["processor"].lower().startswith("a18 pro")
    assert parsing.extract_price(CAPTION) == {"amount": 119900.0, "currency": "INR"}
    tv = parsing.extract_specs('Samsung 65" Neo QLED 4K 144Hz smart TV, Tizen')
    assert tv["display_size"] == "65 inch" and tv["resolution"] == "4K" and tv["os"] == "Tizen"


def test_relevance_matching():
    req = _request()
    assert parsing.mentions_requested("Loving my new iphone 16", req.search)
    assert parsing.mentions_requested("Day 3 with it #iphone16", req.search)       # hashtag run-together
    assert not parsing.mentions_requested("My iPhone 15 review", req.search)
    cat = req.search.model_copy(update={"product": "smartphones", "brand": None})
    assert parsing.mentions_requested("Best android phone under 20k", cat)
    assert not parsing.mentions_requested("My new 4K OLED tv setup", cat)
    assert parsing.derive_hashtags(req.search) == ["iphone16", "appleiphone16", "smartphone"]
    assert parsing.is_sponsored({"caption": CAPTION})                              # #ad


# ── engine ingestion (no browser) ───────────────────────────────────────────

def test_engine_ingest_merges_posts_profiles_comments():
    eng = InstagramEngine(EngineConfig())
    assert eng.ingest({"data": {"xdt_api__v1__media__shortcode__web_info": {"items": [V1_CAROUSEL]}}}) == 1
    eng.ingest(PROFILE_PAYLOAD)
    eng._current = "C1abcDEF234"
    eng.ingest(COMMENTS_PAYLOAD)                     # comments-only payload -> post on screen
    eng.ingest(COMMENTS_PAYLOAD)                     # repeated page -> no duplicates
    post = eng.posts["C1abcDEF234"]
    assert [c["comment_id"] for c in post["comments"]] == ["c1", "c2", "c3"]
    assert eng.profiles["techreviewer"]["follower_count"] == 54000


# ── adapter filter + mapper ─────────────────────────────────────────────────

def _post(raw=V1_CAROUSEL) -> dict:
    p = parsing.parse_media_item(raw)
    p["scraped_at"] = datetime.now(timezone.utc).isoformat()
    p["source_query"] = "#iphone16"
    return p


def test_reject_reasons():
    req = _request()
    window = resolve_window(req.scraping_options.date_range)
    assert InstagramAdapter.reject_reason(_post(), req, window) is None
    off = _post(); off["caption"] = "iPhone 16 GIVEAWAY time!"
    assert InstagramAdapter.reject_reason(off, req, window) == "excluded_keyword"
    other = _post(); other["caption"] = "Galaxy S25 camera samples"
    assert InstagramAdapter.reject_reason(other, req, window) == "not_about_requested_product"
    old = _post(); old["taken_at"] = "2015-01-01T00:00:00+00:00"
    assert InstagramAdapter.reject_reason(old, req, window) == "out_of_date_range"
    undated = _post(); undated["taken_at"] = None
    assert InstagramAdapter.reject_reason(undated, req, window) is None            # missing data keeps


def test_remove_duplicates_keeps_most_engaged_repost():
    a = _post(); b = _post(); b["shortcode"] = "Other111"; b["like_count"] = 9999
    kept, removed = InstagramAdapter._remove_duplicates([a, b])
    assert removed == 1 and kept[0]["shortcode"] == "Other111"


def test_mapper_full_record_passes_pipeline():
    post = _post()
    post["author_profile"] = parsing.find_profile(PROFILE_PAYLOAD)
    post["comments"] = parsing.merge_comments(post["comments"], [
        parsing.parse_comment(c) for c in COMMENTS_PAYLOAD["comments"]])
    req = _request()
    [rec] = mapper.build_records(post, req, "ig_job_test")
    d = rec.to_mongo()
    assert d["source"]["platform"] == "instagram" and d["source"]["source_item_id"] == "C1abcDEF234"
    assert d["content"]["hashtags"][:2] == ["iphone16", "apple"] and "apple" in d["content"]["mentions"]
    assert {m["media_type"] for m in d["content"]["media"]} == {"image", "video"}
    assert d["content"]["sentiment"] and d["content"]["is_sponsored"] is True
    assert d["metrics"]["engagement"]["likes"] == 1520 and d["metrics"]["author_followers"] == 54000
    assert d["author"]["author_type"] == "influencer" and d["author"]["influencer_tier"] == "micro"
    assert d["product_attributes"]["specifications"]["storage"] == "256 GB"
    assert d["taxonomy"]["category"] == "smartphones" and d["taxonomy"]["industry"] == "Electronics"
    assert d["commercial"]["price"]["selling_price"] == {"amount": 119900.0, "currency": "INR"}
    assert "https://apple.com/in/iphone-16-pro" in d["entities"]["product_urls"]
    assert [r["review_type"] for r in d["reviews"]] == ["comment"] * 3
    assert d["review_summary"]["comments_extracted"] == 3
    assert sum(d["review_summary"]["sentiment_distribution"].values()) == 3

    normalizer.finalize([rec])
    assert rec.quality.status == "accepted"
    split = split_records([rec])
    # Instagram (a social platform) routes to its own per-platform post/
    # comment collections, not the e-commerce products/retailers/reviews
    # ones -- see collection_splitter.split_records.
    assert len(split["instagram_posts"]) == 1
    assert split["instagram_posts"][0]["post_id"] == "C1abcDEF234"
    assert len(split["instagram_comments"]) == 3
    assert split["social_users"][0]["display_name"] == "Tech Reviewer"


def test_flags_switch_fields_off():
    post = _post()
    req = _request(include_images=False, include_videos=False, include_engagement=False,
                   include_comments=False, include_product_specs=False, include_product_urls=False,
                   perform_sentiment_analysis=False, detect_influencer=False)
    d = mapper.build_records(post, req, "ig_job_test")[0].to_mongo()
    assert d["content"]["media"] == [] and "sentiment" not in d["content"]
    assert d["metrics"]["engagement"]["likes"] is None
    assert d["reviews"] == [] and d["review_summary"] is None
    assert d["product_attributes"]["specifications"] == {}
    assert "product_urls" not in d["entities"] and d["author"]["author_type"] == "user"


# ── fixes from the first live run ───────────────────────────────────────────

def test_hashtags_with_combining_marks_and_other_scripts():
    tags = parsing.extract_hashtags("Test #i̇phone17 #viralreeĺs #बजट_फोन. #2024 #iPhone16")
    assert tags == ["iphone17", "viralreels", "बजट_फोन", "iphone16"]


def test_profile_from_page_meta():
    prof = parsing.profile_from_meta(
        {"description": "12.5K Followers, 300 Following, 812 Posts - See Instagram photos and videos "
                        "from Tech Guy (@techguy)",
         "title": "Tech Guy (@techguy) • Instagram photos and videos", "verified": True}, "techguy")
    assert (prof["follower_count"], prof["following_count"], prof["media_count"]) == (12500, 300, 812)
    assert prof["full_name"] == "Tech Guy" and prof["is_verified"] is True
    assert parsing.profile_from_meta({"description": "nothing here"}, "x") is None


def test_emoji_and_slang_sentiment():
    assert mapper.sentiment_of("iPhone 17 ❤️❤️") == "positive"
    assert mapper.sentiment_of("bakwas phone \U0001f44e") == "negative"
    assert mapper.sentiment_of("Price") == "unclassified"            # no signal stays unclassified


def test_caption_not_counted_as_comment():
    post = _post()
    post["comments"] = [
        {"comment_id": "own", "text": post["caption"], "username": "techreviewer"},
        {"comment_id": "x1", "text": "Nice phone", "username": "someone"},
    ]
    d = mapper.build_records(post, _request(), "ig_job_test")[0].to_mongo()
    assert [r["review_id"] for r in d["reviews"]] == ["x1"]


def test_shares_and_reposts():
    raw = {**V1_CAROUSEL, "reshare_count": 356, "media_repost_count": 24, "share_count_disabled": False}
    p = parsing.parse_media_item(raw)
    assert (p["share_count"], p["repost_count"]) == (356, 24)
    d = mapper.build_records(p | {"scraped_at": "2026-12-08"}, _request(), "ig_job_t")[0].to_mongo()
    assert d["metrics"]["engagement"]["shares"] == 356
    assert d["metrics"]["repost"] == 24
    hidden = parsing.parse_media_item({**raw, "share_count_disabled": True})
    assert hidden["share_count"] is None and hidden["repost_count"] == 24     # hidden = unknown, not 0
    zero = parsing.parse_media_item({**raw, "reshare_count": 0, "media_repost_count": 0})
    assert (zero["share_count"], zero["repost_count"]) == (0, 0)
    off = mapper.build_records(p | {"scraped_at": "2026-12-08"}, _request(include_engagement=False),
                               "ig_job_t")[0].to_mongo()
    assert off["metrics"]["repost"] is None and off["metrics"]["engagement"]["shares"] is None


def test_all_comments_paged_through_api(monkeypatch):
    """3 top-level pages + replies paged both ways; limit respected."""
    import asyncio as _asyncio

    def c(pk, kids=0):
        return {"pk": pk, "text": f"comment {pk}", "created_at": NOW_TS,
                "user": {"username": f"u{pk}"}, "child_comment_count": kids}

    pages = {
        None: {"comments": [c("1"), c("2", kids=3)], "next_min_id": "A"},
        "A": {"comments": [c("3"), c("4")], "next_min_id": "B"},
        "B": {"comments": [c("5")]},                                   # no cursor -> last page
    }
    replies = {
        "": {"child_comments": [c("2a")], "has_more_tail_child_comments": True, "next_max_child_cursor": "T",
             "has_more_head_child_comments": True, "next_min_child_cursor": "H"},
        "?max_id=T": {"child_comments": [c("2b")]},
        "?min_id=H": {"child_comments": [c("2c")]},
    }
    calls = []

    async def fake_fetch(self, page, url):
        calls.append(url)
        if "/child_comments/" in url:
            return replies[url.split("/child_comments/")[1]]
        cur = url.split("min_id=")[1] if "min_id=" in url else None
        return pages[cur]

    async def no_sleep(*a, **k):
        return None

    monkeypatch.setattr(InstagramEngine, "_fetch_json", fake_fetch)
    monkeypatch.setattr("app.platforms.instagram.engine.asyncio.sleep", no_sleep)

    eng = InstagramEngine(EngineConfig())
    got = _asyncio.run(eng._fetch_all_comments(None, "999", None))
    ids = [x["comment_id"] for x in got]
    assert ids[:5] == ["1", "2", "3", "4", "5"] and set(ids[5:]) == {"2a", "2b", "2c"}
    assert all(x["parent_comment_id"] == "2" for x in got[5:])

    # limit caps top-level comments only -- a kept comment (here "2") always
    # brings all of its own replies along (see _fetch_all_comments'/
    # parsing.limit_comments's docstrings: "max_comments_per_post counts
    # comments, not replies").
    limited = _asyncio.run(eng._fetch_all_comments(None, "999", 3))
    limited_ids = [x["comment_id"] for x in limited]
    assert limited_ids[:3] == ["1", "2", "3"] and set(limited_ids[3:]) == {"2a", "2b", "2c"}

    async def failing(self, page, url):
        return None
    monkeypatch.setattr(InstagramEngine, "_fetch_json", failing)
    assert _asyncio.run(eng._fetch_all_comments(None, "999", None)) is None   # -> scroll fallback


# ── language detection & social-only fields ────────────────────────────────

@pytest.mark.parametrize("text,expected", [
    ("SAMSUNG CRYSTAL UHD 4K TV 75inches BEI 2,950,000 Simu 0765870358", "en"),       # was 'de'
    ("Samsung crystal 4k vision ai 108cm (43inches) tv #unboxing #samsung #samsungtv", "en"),  # was 'sv'
    ('Welcome to samsung OLED TV 0676760026 55"....4,000,000/= #samsung #tech', "en"),  # was 'tl'
    ("Este televisor Samsung tiene una imagen increíble y el sonido es muy bueno para el precio", "es"),
    ("सैमसंग का नया टीवी बहुत अच्छा है, तस्वीर और आवाज़ दोनों शानदार हैं", "hi"),
    ("🔥🔥🔥", None),
])
def test_caption_language(text, expected):
    assert parsing.detect_post_language(text, "en") == expected


def test_language_on_record_and_comments():
    post = _post()
    post["caption"] = "SAMSUNG CRYSTAL UHD 4K TV 75inches BEI 2,950,000 Simu 0765870358 #samsungtv iphone 16"
    d = mapper.build_records(post, _request(), "ig_job_t")[0].to_mongo()
    assert d["content"]["language"] == d["content"]["original_language"] == "en"
    assert all("language" in c for c in d["reviews"])


def test_social_fields_only_on_social_platforms():
    rec = mapper.build_records(_post(), _request(), "ig_job_t")[0]
    social = rec.to_mongo()
    assert "engagement" in social["metrics"] and "hashtags" in social["content"]
    assert "repost" in social["metrics"]

    rec.source.platform = "amazon"           # same record shape, e-commerce platform
    ecommerce = rec.to_mongo()
    for block, field in (("metrics", "engagement"), ("metrics", "author_followers"), ("metrics", "reach"),
                         ("content", "hashtags"), ("content", "mentions")):
        assert field not in ecommerce[block], f"{block}.{field} leaked into e-commerce output"
    assert "rating" in ecommerce["metrics"] and "text" in ecommerce["content"]   # normal fields stay


def test_ecommerce_spreadsheet_has_no_social_columns(tmp_path, monkeypatch):
    import openpyxl
    from app.storage.local_storage import LocalStorage
    monkeypatch.setattr(settings, "export_excel", True)
    rec = mapper.build_records(_post(), _request(), "amz_job_t")[0]
    rec.source.platform = "amazon"
    paths = LocalStorage(str(tmp_path)).export_records("amazon", "amz_job_t", [rec], "phone",
                                                       json_file=False, csv_file=True)
    header = next(openpyxl.load_workbook(paths["excel"], read_only=True).active.iter_rows(values_only=True))
    csv_header = open(paths["csv"], encoding="utf-8-sig").readline()
    for col in ("metrics.engagement.shares", "metrics.author_followers", "content.hashtags", "metrics.repost"):
        assert col not in header and col not in csv_header
