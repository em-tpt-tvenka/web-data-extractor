from __future__ import annotations

import asyncio
import csv
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import settings
from app.core.exceptions import PlatformNotImplementedError
from app.platforms.instagram import mapper, parsing
from app.platforms.instagram.adapter import InstagramAdapter
from app.platforms.instagram.options import InstagramOptions
from app.schemas.social import (
    SOCIAL_REQUEST_EXAMPLE,
    SOCIAL_REQUEST_TEMPLATE,
    SocialScrapeRequest,
    map_category,
)
from app.storage.local_storage import LocalStorage

from tests.test_instagram import PROFILE_PAYLOAD, V1_CAROUSEL, _post


def _filled(**over) -> dict:
    body = json.loads(json.dumps(SOCIAL_REQUEST_EXAMPLE))
    for k, v in over.items():
        body[k] = v
    return body


# ── request format ──────────────────────────────────────────────────────────

def test_blank_template_reports_the_two_required_fields():
    with pytest.raises(ValidationError) as exc:
        SocialScrapeRequest.model_validate(SOCIAL_REQUEST_TEMPLATE)
    fields = {tuple(e["loc"]) for e in exc.value.errors()}
    assert ("platform",) in fields and ("search", "product") in fields


def test_template_with_required_values_uses_defaults():
    body = json.loads(json.dumps(SOCIAL_REQUEST_TEMPLATE))
    body["platform"] = "Instagram"
    body["search"]["product"] = "smart tv"
    req = SocialScrapeRequest.model_validate(body).to_scrape_request()
    ig = req.platform_options["instagram"]
    assert req.platform.value == "instagram" and req.search.marketplace == "instagram.com"
    assert req.scraping_options.max_products == 20                       # max_records default
    assert req.scraping_options.date_range.type.value == "last_1_year"
    assert all(ig[f] is True for f in ("include_images", "include_comments", "detect_influencer",
                                        "perform_sentiment_analysis", "remove_duplicates"))
    assert ig["category"] == "tv" and ig["content_types"] == [] and ig["country"] is None
    assert req.storage.mongodb is None and req.storage.json_file is None


def test_filled_example_maps_everything():
    req = SocialScrapeRequest.model_validate(SOCIAL_REQUEST_EXAMPLE).to_scrape_request()
    ig = req.platform_options["instagram"]
    assert req.search.product == "Vivo smartphones" and req.search.brand == "Vivo"
    assert req.search.keywords[0] == "Vivo 5G"
    assert req.scraping_options.max_products == 100 and req.scraping_options.max_pages == 10
    assert ig["category"] == "smartphones" and ig["country"] == "IN"
    assert len(ig["content_types"]) == 5 and len(ig["sentiment_filter"]) == 4
    assert (req.storage.mongodb, req.storage.csv, req.storage.json_file) == (False, True, True)
    InstagramOptions(**ig)                                               # adapter accepts it


@pytest.mark.parametrize("bad", [
    {"filters": {"content_types": ["memes"]}},
    {"filters": {"sentiment": ["angry"]}},
    {"filters": {"max_records": -1}},   # 0 is valid now (0 = unlimited)
    {"filters": {"date_range": "custom"}},
    {"search": {"product": "x", "country": "India"}},
    {"platform": "myspace"},
    {"extraction_options": {"include_everything": True}},
])
def test_invalid_values_rejected(bad):
    body = _filled()
    for k, v in bad.items():
        body[k] = v if k == "platform" else {**body[k], **v} if isinstance(body.get(k), dict) else v
    with pytest.raises(ValidationError):
        SocialScrapeRequest.model_validate(body)


def test_facebook_accepted_by_format_but_not_implemented():
    from app.api.v1.social import create_social_job
    req = SocialScrapeRequest.model_validate(_filled(platform="facebook"))
    with pytest.raises(PlatformNotImplementedError):
        asyncio.run(create_social_job(req))


def test_category_mapping():
    assert map_category("Mobiles") == "smartphones"
    assert map_category("Televisions") == "tv"
    assert map_category(None, "gaming laptops") == "laptops"
    assert map_category("Kitchen") == "auto"


# ── content types & sentiment filter ────────────────────────────────────────

def _req(**ig):
    body = _filled()
    body["search"] = {**body["search"], "product": "iPhone 16", "brand": "Apple"}
    req = SocialScrapeRequest.model_validate(body).to_scrape_request()
    req.platform_options["instagram"].update(ig)
    return req


def test_content_types_classification():
    req = _req()
    regular = _post()                                   # #ad in caption -> advertisement
    types = mapper.content_types_of(regular, req)
    assert "advertisements" in types and "customer_feedback" in types and "videos" in types

    influencer = _post()
    influencer["caption"] = "My honest iPhone 16 review after a month"
    influencer["author_profile"] = parsing.find_profile(PROFILE_PAYLOAD)   # 54k followers
    types = mapper.content_types_of(influencer, req)
    assert types[:2] == ["public_posts", "influencer_reviews"]


def test_final_filter_by_content_type_and_sentiment():
    post = _post()
    post["caption"] = "iPhone 16 battery is terrible, very disappointed"
    post["videos"] = []
    post["media_type"] = "image"
    opts = InstagramOptions(content_types=["videos"])
    assert InstagramAdapter.final_reject_reason(post, _req(content_types=["videos"]), opts) \
        == "content_type_not_requested"
    opts = InstagramOptions(sentiment_filter=["positive"])
    assert InstagramAdapter.final_reject_reason(post, _req(sentiment_filter=["positive"]), opts) \
        == "sentiment_not_requested"
    opts = InstagramOptions(sentiment_filter=["negative"])
    assert InstagramAdapter.final_reject_reason(post, _req(sentiment_filter=["negative"]), opts) is None
    all_four = InstagramOptions(sentiment_filter=["positive", "negative", "neutral", "mixed"])
    assert InstagramAdapter.final_reject_reason(post, _req(), all_four) is None    # all four = no filter


# ── storage: CSV with social extra columns ──────────────────────────────────

def test_csv_and_json_per_job(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "export_excel", False)
    req = _req()
    records = mapper.build_records(parsing.parse_media_item(V1_CAROUSEL) | {"scraped_at": "2026-12-01"},
                                   req, "ig_job_t")
    paths = LocalStorage(str(tmp_path)).export_records("instagram", "ig_job_t", records, "iphone 16",
                                                       json_file=True, csv_file=True)
    assert set(paths) == {"json", "csv"}
    with open(paths["csv"], encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1
    row = rows[0]
    for col in ("content.sentiment", "content.content_types", "author.influencer_tier",
                "author.username", "source.country_code"):
        assert col in row, col
    assert row["source.country_code"] == "IN" and row["author.username"] == "techreviewer"
    assert json.loads(row["content.content_types"])[0] == "advertisements"


def test_job_runs_with_storage_from_request(monkeypatch, tmp_path):
    """End to end through the orchestrator: storage.csv/json honoured, no MongoDB."""
    from app.orchestrator.engine import Orchestrator
    from app.orchestrator.job_manager import JobManager
    from app.platforms.base import ScrapeResult
    from app.platforms.registry import get_adapter

    monkeypatch.setattr(settings, "use_mongodb", False)
    monkeypatch.setattr(settings, "mongo_uri", "mongodb://127.0.0.1:1")
    monkeypatch.setattr(settings, "jobs_dir", str(tmp_path / "jobs"))
    monkeypatch.setattr(settings, "export_dir", str(tmp_path / "exports"))
    monkeypatch.setattr(settings, "export_excel", False)
    monkeypatch.setattr(JobManager, "_dispatch", staticmethod(lambda job_id: None))

    async def fake_scrape(request, options, run_id):
        return ScrapeResult(raw_products=[parsing.parse_media_item(V1_CAROUSEL)])
    monkeypatch.setattr(get_adapter("instagram"), "scrape", fake_scrape)

    async def flow():
        req = SocialScrapeRequest.model_validate(SOCIAL_REQUEST_EXAMPLE).to_scrape_request()
        created = await JobManager().create_job(req)
        await Orchestrator().run_job(created.job_id)
        return await JobManager().get_job(created.job_id)

    st = asyncio.run(flow())
    assert st.status.value == "completed", st.error
    assert set(st.exports) == {"json", "csv"} and all(Path(p).exists() for p in st.exports.values())
    assert st.execution_meta["storage"] == {"mongodb": False, "files": ["csv", "json"]}
