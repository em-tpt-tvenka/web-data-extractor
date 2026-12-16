from __future__ import annotations

from typing import Any

from pymongo import UpdateOne

from app.core.config import settings
from app.core.logging import get_logger
from app.schemas.record import SocialMentionRecord
from app.storage.database import get_db

_log = get_logger("record_repository")

# A multi-post job can reach tens of thousands of embedded comments in one
# upsert_many call; one unbounded bulk_write over all of them at once risks a
# stalled/oversized write and builds the whole ops list in memory at once.
# Chunked the same way ReviewSentimentRepository.upsert_many already batches.
_BULK_CHUNK_SIZE = 500


def _cap_youtube_comments(doc: dict[str, Any]) -> dict[str, Any]:
    """Keep a YouTube video document under MongoDB's 16 MB limit: embed at
    most ``youtube_record_max_embedded_comments`` comments + replies, chosen by
    engagement (likes, then reply count). ``doc`` is a shallow copy owned by
    the caller; the shared record dict (also used by the splitter and the
    export, which keep every comment) is never modified."""
    if (doc.get("source") or {}).get("platform") != "youtube":
        return doc
    reviews = doc.get("reviews")
    limit = settings.youtube_record_max_embedded_comments
    total = sum(1 + len(r.get("replies") or []) for r in reviews or [] if isinstance(r, dict))
    if limit is None or not isinstance(reviews, list) or total <= limit:
        doc["reviews_truncated"] = False  # clear a flag left by an earlier, bigger scrape
        return doc

    def engagement(i: int) -> tuple[int, int]:
        r = reviews[i] if isinstance(reviews[i], dict) else {}
        return int(r.get("like_count") or 0), len(r.get("replies") or [])

    budget = limit
    kept: dict[int, dict] = {}
    for i in sorted(range(len(reviews)), key=engagement, reverse=True):
        r = reviews[i]
        if budget <= 0:
            break
        if not isinstance(r, dict):
            continue
        replies = r.get("replies") or []
        room = budget - 1
        kept[i] = r if len(replies) <= room else {**r, "replies": replies[:room]}
        budget -= 1 + len(kept[i].get("replies") or [])

    doc["reviews"] = [kept[i] for i in sorted(kept)]  # original order
    doc["reviews_truncated"] = True
    doc["reviews_in_record"] = limit - budget
    doc["reviews_total"] = total
    _log.warning(
        "event=youtube_record_comments_capped record_id=%s kept=%d total=%d",
        doc.get("_id"), limit - budget, total,
    )
    return doc


class RecordRepository:
    @property
    def _col(self):
        return get_db().records

    async def existing_ids_by_source(
        self, tenant_id: str, platform: str, source_item_ids: list[str], *, enabled: bool | None = None
    ) -> dict[str, str]:
        """``enabled`` overrides settings.use_mongodb for one job."""
        ids = [s for s in set(source_item_ids) if s]
        if not ids or not (settings.use_mongodb if enabled is None else enabled):
            return {}
        cursor = self._col.find(
            {
                "tenant.tenant_id": tenant_id,
                "source.platform": platform,
                "source.source_item_id": {"$in": ids},
            },
            {"_id": 1, "source.source_item_id": 1},
        )
        out: dict[str, str] = {}
        async for doc in cursor:
            out[doc["source"]["source_item_id"]] = doc["_id"]
        return out

    async def upsert_many(
        self, records: list[SocialMentionRecord | dict[str, Any]], *, enabled: bool | None = None
    ) -> int:
        """Accepts either SocialMentionRecord objects or already-dumped dicts
        (STORE-7: the orchestrator dumps .to_mongo() once and threads the
        same dicts through here, collections_repository, and local_storage,
        instead of each of the three re-dumping the same record). A single
        malformed record (STORE-3: e.g. missing an expected key) is skipped
        and logged rather than aborting the whole batch's writes.
        ``enabled`` overrides settings.use_mongodb for one job."""
        if not records or not (settings.use_mongodb if enabled is None else enabled):
            return 0  # local-only mode: records are saved by the JSON/Excel export
        ops = []
        skipped = 0
        for record in records:
            rid = record.get("_id") if isinstance(record, dict) else getattr(record, "id", None)
            try:
                doc = record.to_mongo() if isinstance(record, SocialMentionRecord) else dict(record)
                doc = _cap_youtube_comments(doc)
                record_id = doc.pop("_id")
                lifecycle = doc.pop("lifecycle")
                set_fields = {
                    **doc,
                    "lifecycle.last_seen_at": lifecycle["last_seen_at"],
                    "lifecycle.record_status": lifecycle["record_status"],
                }
            except Exception as exc:
                skipped += 1
                _log.error("event=record_transform_failed record_id=%s error=%s", rid, exc)
                continue
            ops.append(
                UpdateOne(
                    {"_id": record_id},
                    {
                        "$set": set_fields,
                        "$setOnInsert": {"lifecycle.first_seen_at": lifecycle["first_seen_at"]},
                    },
                    upsert=True,
                )
            )
        if not ops:
            return 0
        written = 0
        for i in range(0, len(ops), _BULK_CHUNK_SIZE):
            result = await self._col.bulk_write(ops[i : i + _BULK_CHUNK_SIZE], ordered=False)
            written += (result.upserted_count or 0) + (result.modified_count or 0)
        if skipped:
            _log.warning("event=upsert_partial_success written=%d skipped=%d total=%d",
                        written, skipped, len(records))
        return written
