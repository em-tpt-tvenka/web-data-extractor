import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.orchestrator.job_manager import JobManager
from app.platforms import registry
from app.platforms.twitter.engine import _first_visible_locator
from app.platforms.twitter.options import TwitterOptions
from app.platforms.twitter.mapper import build_records
from app.schemas.scraping import JobStatus, ScrapeJobRequest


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

    class FakePage:
        def locator(self, selector: str):
            return FakeLocator(selector, visible=selector == "article")

    locator = await _first_visible_locator(
        FakePage(), ("article[data-testid='tweet']", "article"), timeout_ms=1
    )

    assert locator is not None
    assert locator.selector == "article"
