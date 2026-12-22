from typing import Annotated

from fastapi import APIRouter, Body, status

from app.orchestrator.job_manager import job_manager as _manager
from app.schemas.scraping import (
    _AMAZON_REQUEST_EXAMPLE,
    _INSTAGRAM_REQUEST_EXAMPLE,
    _REQUEST_EXAMPLE,
    _TWITTER_REQUEST_EXAMPLE,
    JobCreatedResponse,
    ScrapeJobRequest,
)

router = APIRouter(prefix="/scraping", tags=["scraping"])

_EXAMPLES = {
    "alibaba": {
        "summary": "Alibaba product + review scrape",
        "value": _REQUEST_EXAMPLE,
    },
    "amazon": {
        "summary": "Amazon product + review scrape",
        "value": _AMAZON_REQUEST_EXAMPLE,
    },
    "instagram": {
        "summary": "Instagram electronics posts + comments (social media)",
        "value": _INSTAGRAM_REQUEST_EXAMPLE,
    },
    "youtube": {
        "summary": "YouTube videos + comments + likes scrape",
        "value": {
            "platform": "youtube",
            "search": {
                "product": "Galaxy S26 Ultra",
                "brand": "Samsung",
                "keywords": ["review"],
                "marketplace": "youtube.com",
                "language": "en",
            },
            "scraping_options": {
                "max_products": 10,
                "max_pages": 1,
                "date_range": {"type": "last_1_year"},
            },
            "platform_options": {
                "youtube": {
                    # No max_videos / max_comments_per_video: every video and
                    # comment inside date_range is fetched. Add them to cap.
                    "order": "relevance",
                    "include_replies": True,
                }
            },
        },
    },
    "twitter": {
        "summary": "Twitter/X electronics social media scrape",
        "value": _TWITTER_REQUEST_EXAMPLE,
    },
    "google_news": {
        "summary": "Google News RSS brand/product mentions (media voice)",
        "value": {
            "platform": "google_news",
            "search": {
                "product": "Galaxy S26 Ultra",
                "brand": "Samsung",
                "keywords": ["review", "launch"],
                "marketplace": "news.google.com",
                "language": "en",
            },
            "scraping_options": {
                "max_products": 50,
                "max_pages": 1,
                "date_range": {"type": "last_1_year"},
            },
            "platform_options": {
                "google_news": {
                    # No max_articles: every article the RSS feed returns in
                    # date_range is fetched. Add it to cap.
                    "language": "en",
                    "country": "US",
                }
            },
        },
    },
}

@router.post("/jobs", response_model=JobCreatedResponse, status_code=status.HTTP_202_ACCEPTED)
async def create_scrape_job(
    request: Annotated[ScrapeJobRequest, Body(openapi_examples=_EXAMPLES)],
) -> JobCreatedResponse:
    return await _manager.create_job(request)
