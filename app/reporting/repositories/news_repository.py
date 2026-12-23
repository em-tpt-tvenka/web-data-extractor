"""Read-side access to the media/news voice reporting domain -- reads the
``news_mentions`` collection (Google News RSS adapter, read-only). Combines
the Mongo read and the filter/normalize step in one class since this is a
single-collection domain (unlike the review/social domains' separate
repository+service split)."""

from __future__ import annotations

from datetime import date
from typing import Any

from app.core.logging import get_logger
from app.reporting.nlp.sentiment_classifier import classify
from app.reporting.schemas.report_request import SummaryFiltersIn
from app.reporting.utils.report_helpers import parse_review_date
from app.storage.database import get_db

_log = get_logger("reporting.news")


class NewsRepository:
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

    async def fetch(self, filters: SummaryFiltersIn) -> list[dict]:
        wanted_brands_lc = {b.lower() for b in (filters.brands or [])}
        dr = filters.date_range
        start: date | None = dr.start if dr else None
        end: date | None = dr.end if dr else None

        out: list[dict] = []
        cursor = self._db["news_mentions"].find(self._scope_query(filters))
        async for m in cursor:
            brand = m.get("brand")
            if wanted_brands_lc and (brand or "").lower() not in wanted_brands_lc:
                continue

            d = parse_review_date(m.get("published_at"))
            if (start or end) and d is None:
                continue  # dated filter: undated articles can't be confirmed in range
            if start and d and d < start:
                continue
            if end and d and d > end:
                continue

            text = m.get("snippet") or m.get("title") or ""
            sentiment = m.get("sentiment") or classify(None, text)

            out.append({
                "article_id": m.get("article_id"),
                "title": m.get("title"),
                "source_name": m.get("source_name") or "Unknown",
                "sentiment": sentiment,
                "rating": None,
                "date": d,
                "brand": brand,
                "keyword": m.get("linked_product_name"),
                # News Intelligence extras (absent on any pre-upgrade stored
                # row -- every consumer below treats these as optional).
                "provider": m.get("provider") or "google_news",
                "article_type": m.get("article_type"),
                "relevance_score": m.get("relevance_score"),
                "country_code": m.get("country_code"),
            })

        _log.info("event=news_data_fetched matched=%d", len(out))
        return out
