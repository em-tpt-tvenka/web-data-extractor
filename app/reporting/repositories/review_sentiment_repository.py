"""Persistence for ``report_review_sentiments`` (one row per scraped review's
computed sentiment/aspects/complaints)."""

from __future__ import annotations

from typing import Any

from pymongo import ReplaceOne

from app.reporting.repositories import REPORT_REVIEW_SENTIMENTS
from app.reporting.schemas.review_sentiment import ReviewSentiment
from app.storage.database import get_db

_BATCH_SIZE = 500


class ReviewSentimentRepository:
    @property
    def _col(self):
        return get_db()[REPORT_REVIEW_SENTIMENTS]

    async def upsert_many(self, rows: list[ReviewSentiment]) -> int:
        if not rows:
            return 0
        written = 0
        for i in range(0, len(rows), _BATCH_SIZE):
            batch = rows[i : i + _BATCH_SIZE]
            ops = [
                ReplaceOne({"_id": row.id}, row.to_mongo(), upsert=True)
                for row in batch
            ]
            result = await self._col.bulk_write(ops, ordered=False)
            written += result.upserted_count + result.modified_count
        return written

    async def for_review_ids(self, review_ids: list[str]) -> list[dict]:
        cursor = self._col.find({"review_id": {"$in": review_ids}})
        return [doc async for doc in cursor]

    async def for_scope(
        self, *, tenant_id: str | None, project_id: str | None, platforms: list[str] | None,
    ) -> dict[str, dict[str, Any]]:
        """Every precomputed row in this tenant/project/platform scope, keyed by
        its own ``_id`` (``f"{platform}:{product_id}:{review_id}"``) -- the
        same key ``ReportDataService.fetch()`` builds per review, so a row can
        be looked up directly instead of requiring the review ids upfront."""
        query: dict[str, Any] = {}
        if tenant_id is not None:
            query["tenant_id"] = tenant_id
        if project_id is not None:
            query["project_id"] = project_id
        if platforms:
            query["platform"] = {"$in": list(platforms)}
        cursor = self._col.find(query)
        return {doc["_id"]: doc async for doc in cursor}
