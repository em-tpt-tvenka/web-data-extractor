"""Read-side access to the social-engagement reporting domain -- reads
``instagram_posts``/``twitter_posts``/``youtube_videos`` (all scraped,
never written here). Parallel to ``review_sentiment_repository.py`` but
pure read, no persistence of its own."""

from __future__ import annotations

from typing import Any

from app.reporting.schemas.report_request import SummaryFiltersIn
from app.storage.database import get_db

# collection name -> the "platform" value its documents carry.
_SOCIAL_COLLECTIONS = {
    "instagram_posts": "instagram",
    "twitter_posts": "twitter",
    "youtube_videos": "youtube",
}


class SocialDataRepository:
    @property
    def _db(self):
        return get_db()

    @staticmethod
    def _scope_query(filters: SummaryFiltersIn) -> dict:
        q: dict[str, Any] = {}
        if filters.tenant_id is not None:
            q["tenant_id"] = filters.tenant_id
        if filters.project_id is not None:
            q["project_id"] = filters.project_id
        return q

    async def fetch_posts(self, filters: SummaryFiltersIn) -> list[dict]:
        q = self._scope_query(filters)
        wanted_platforms = set(filters.platforms or [])
        out: list[dict] = []
        for collection, platform in _SOCIAL_COLLECTIONS.items():
            if wanted_platforms and platform not in wanted_platforms:
                continue
            cursor = self._db[collection].find(q)
            async for doc in cursor:
                out.append(doc)
        return out
