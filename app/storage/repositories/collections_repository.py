

from __future__ import annotations

from datetime import datetime, timezone

from pymongo import ASCENDING, UpdateOne
from pymongo.errors import BulkWriteError, PyMongoError

from app.core.logging import get_logger
from app.processing.collection_splitter import split_records
from app.schemas.record import SocialMentionRecord
from app.storage.database import get_db

_log = get_logger("collections_repository")

PRODUCTS, REVIEWS, RETAILERS = "products", "reviews", "retailers"
YOUTUBE_VIDEOS, YOUTUBE_COMMENTS = "youtube_videos", "youtube_comments"
SOCIAL_USERS = "social_users"
# Instagram/Twitter's post+comment collections, mirroring the YouTube pair
# above -- app.processing.collection_splitter emits one "<platform>_posts" /
# "<platform>_comments" key per social platform it saw, saved generically in
# save_scraped_data below; these two platforms get named constants + real
# indexes since they're already live, same as YOUTUBE_VIDEOS/YOUTUBE_COMMENTS.
INSTAGRAM_POSTS, INSTAGRAM_COMMENTS = "instagram_posts", "instagram_comments"
TWITTER_POSTS, TWITTER_COMMENTS = "twitter_posts", "twitter_comments"
NEWS_MENTIONS = "news_mentions"

# A product/retailer scraped repeatedly over a long operational lifetime
# would otherwise grow this array forever; it's provenance/audit-trail only
# (reporting reads the `reviews` collection's own `source_record_id`
# instead), so capping it is safe.
_SOURCE_RECORD_IDS_CAP = 1000

# A multi-post Twitter job (up to 5000 comments/post) can reach tens of
# thousands of ops in one save_scraped_data call; one unbounded bulk_write
# over all of them risks a stalled/oversized write and builds the whole ops
# list in memory at once. Chunked the same way
# ReviewSentimentRepository.upsert_many already batches.
_BULK_CHUNK_SIZE = 500

_INDEXES = {
    PRODUCTS: [
        ([("platform", ASCENDING), ("product_id", ASCENDING)], {"unique": True, "name": "uq_platform_product"}),
        ([("retailer_id", ASCENDING)], {"name": "retailer"}),
        ([("brand", ASCENDING)], {"name": "brand"}),
        ([("category", ASCENDING)], {"name": "category"}),
        ([("tenant_id", ASCENDING)], {"name": "tenant"}),
    ],
    RETAILERS: [
        ([("platform", ASCENDING), ("retailer_id", ASCENDING)],
         {"unique": True, "name": "uq_platform_retailer"}),
        ([("tenant_id", ASCENDING)], {"name": "tenant"}),
    ],
    REVIEWS: [
        ([("platform", ASCENDING), ("product_id", ASCENDING), ("review_type", ASCENDING),
          ("review_id", ASCENDING)],
         {"unique": True, "name": "uq_platform_product_type_review"}),
        ([("platform", ASCENDING), ("product_id", ASCENDING), ("review_date", ASCENDING)],
         {"name": "product_review_date"}),
        ([("tenant_id", ASCENDING)], {"name": "tenant"}),
    ],
    YOUTUBE_VIDEOS: [
        ([("platform", ASCENDING), ("video_id", ASCENDING)], {"unique": True, "name": "uq_youtube_video"}),
        ([("linked_product_id", ASCENDING)], {"name": "linked_product"}),
        ([("published_at", ASCENDING)], {"name": "published_at"}),
        ([("tenant_id", ASCENDING)], {"name": "tenant"}),
    ],
    YOUTUBE_COMMENTS: [
        ([("video_id", ASCENDING), ("comment_id", ASCENDING)], {"unique": True, "name": "uq_youtube_comment"}),
        ([("linked_product_id", ASCENDING)], {"name": "linked_product"}),
        ([("video_id", ASCENDING), ("published_at", ASCENDING)], {"name": "video_comment_date"}),
        ([("tenant_id", ASCENDING)], {"name": "tenant"}),
    ],
    SOCIAL_USERS: [
        ([("platform", ASCENDING), ("user_id", ASCENDING)], {"unique": True, "name": "uq_platform_social_user"}),
        ([("username", ASCENDING)], {"name": "username"}),
        ([("user_type", ASCENDING)], {"name": "user_type"}),
        ([("tenant_id", ASCENDING)], {"name": "tenant"}),
    ],
    INSTAGRAM_POSTS: [
        ([("platform", ASCENDING), ("post_id", ASCENDING)], {"unique": True, "name": "uq_instagram_post"}),
        ([("linked_product_id", ASCENDING)], {"name": "linked_product"}),
        ([("published_at", ASCENDING)], {"name": "published_at"}),
        ([("tenant_id", ASCENDING)], {"name": "tenant"}),
    ],
    INSTAGRAM_COMMENTS: [
        ([("post_id", ASCENDING), ("comment_id", ASCENDING)], {"unique": True, "name": "uq_instagram_comment"}),
        ([("post_id", ASCENDING), ("posted_date", ASCENDING)], {"name": "post_comment_date"}),
        ([("tenant_id", ASCENDING)], {"name": "tenant"}),
    ],
    TWITTER_POSTS: [
        ([("platform", ASCENDING), ("post_id", ASCENDING)], {"unique": True, "name": "uq_twitter_post"}),
        ([("linked_product_id", ASCENDING)], {"name": "linked_product"}),
        ([("published_at", ASCENDING)], {"name": "published_at"}),
        ([("tenant_id", ASCENDING)], {"name": "tenant"}),
    ],
    TWITTER_COMMENTS: [
        ([("post_id", ASCENDING), ("comment_id", ASCENDING)], {"unique": True, "name": "uq_twitter_comment"}),
        ([("post_id", ASCENDING), ("posted_date", ASCENDING)], {"name": "post_comment_date"}),
        ([("tenant_id", ASCENDING)], {"name": "tenant"}),
    ],
    NEWS_MENTIONS: [
        ([("platform", ASCENDING), ("article_id", ASCENDING)], {"unique": True, "name": "uq_news_article"}),
        ([("linked_product_id", ASCENDING)], {"name": "linked_product"}),
        ([("published_at", ASCENDING)], {"name": "published_at"}),
        ([("source_name", ASCENDING)], {"name": "source_name"}),
        ([("tenant_id", ASCENDING)], {"name": "tenant"}),
    ],
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _upsert_op(doc: dict, now: str) -> UpdateOne:
    doc = dict(doc)
    _id = doc.pop("_id")
    raw_record_ids = (doc.pop("source_record_ids", None) or [doc.get("source_record_id")])
    # Dedupe (order-preserving) before the $push below: $push + $slice can't
    # also $addToSet the same field in one update (Mongo rejects touching one
    # path twice), so this is the only place duplicates within this call's own
    # ids can be caught before they count against the array's size cap.
    seen_ids: set = set()
    record_ids = []
    for r in raw_record_ids:
        if r and r not in seen_ids:
            seen_ids.add(r)
            record_ids.append(r)
    linked_pids = [p for p in (doc.pop("linked_product_ids", None) or []) if p]
    set_fields = {k: v for k, v in doc.items() if v is not None}
    set_fields["last_seen_at"] = now
    on_insert = {k: None for k, v in doc.items() if v is None}
    on_insert["first_seen_at"] = now
    update = {"$set": set_fields, "$setOnInsert": on_insert}
    if record_ids:
        # $push + $slice keeps only the most recent N instead of growing unbounded.
        update["$push"] = {
            "source_record_ids": {"$each": record_ids, "$slice": -_SOURCE_RECORD_IDS_CAP}
        }
    if linked_pids:
        update["$addToSet"] = {"linked_product_ids": {"$each": linked_pids}}
    return UpdateOne({"_id": _id}, update, upsert=True)


class CollectionsRepository:
    """save_product / save_reviews / save_retailer / save_scraped_data."""

    _indexed_dbs: set[int] = set()

    @property
    def _db(self):
        return get_db()

    async def ensure_indexes(self) -> None:
        """Create the collection indexes. An index that cannot be built (for
        example a unique index over older documents that already contain
        duplicates) is logged and skipped: it must not stop the other
        collections - YouTube videos, social users... - from being saved."""
        db = self._db
        key = id(db.client)
        if key in self._indexed_dbs:
            return
        for name, specs in _INDEXES.items():
            for keys, opts in specs:
                try:
                    await db[name].create_index(keys, **opts)
                except PyMongoError as exc:
                    _log.warning(
                        "event=collection_index_skipped collection=%s index=%s error=%s",
                        name, opts.get("name"), str(exc)[:300],
                    )
        self._indexed_dbs.add(key)

    async def _bulk_upsert(self, collection: str, docs: list[dict]) -> dict:
        """Returns counts with unambiguous, MongoDB-standard semantics
        (STORE-8): ``upserted`` (new documents inserted), ``matched``
        (existing documents the filter found, whether or not any field
        actually changed), ``modified`` (of those matched, how many had a
        field actually change). Previously this returned ``matched`` under
        the key ``updated``, inconsistent with
        ``record_repository.upsert_many``'s own count (which uses
        ``modified``) -- the same job could show ``records_written: 0`` next
        to a ``collections_saved`` count that looked nonzero for the exact
        same batch, simply because the two meant different things."""
        if not docs:
            return {"upserted": 0, "matched": 0, "modified": 0, "errors": 0}
        now = _now()
        totals = {"upserted": 0, "matched": 0, "modified": 0, "errors": 0}
        for i in range(0, len(docs), _BULK_CHUNK_SIZE):
            chunk = docs[i : i + _BULK_CHUNK_SIZE]
            try:
                res = await self._db[collection].bulk_write([_upsert_op(d, now) for d in chunk], ordered=False)
                totals["upserted"] += res.upserted_count or 0
                totals["matched"] += res.matched_count or 0
                totals["modified"] += res.modified_count or 0
            except BulkWriteError as exc:
                details = exc.details or {}
                errors = details.get("writeErrors") or []
                # writeErrors[i]["index"] is this bulk_write call's own ops-list
                # position, i.e. an index into `chunk` -- mapped back to the
                # submitted doc's _id so a partial failure is diagnosable (which
                # review_ids failed), not just how many failed.
                failed = []
                for e in errors[:20]:
                    idx = e.get("index")
                    doc = chunk[idx] if isinstance(idx, int) and 0 <= idx < len(chunk) else None
                    failed.append((idx, doc.get("_id") if doc else None, e.get("errmsg")))
                _log.error("event=collection_bulk_partial collection=%s errors=%d failed=%s",
                           collection, len(errors), failed)
                totals["upserted"] += details.get("nUpserted", 0)
                totals["matched"] += details.get("nMatched", 0)
                totals["modified"] += details.get("nModified", 0)
                totals["errors"] += len(errors)
        return totals

    async def save_product(self, products: dict | list[dict]) -> dict:
        return await self._bulk_upsert(PRODUCTS, products if isinstance(products, list) else [products])

    async def save_retailer(self, retailers: dict | list[dict]) -> dict:
        return await self._bulk_upsert(RETAILERS, retailers if isinstance(retailers, list) else [retailers])

    async def save_reviews(self, reviews: list[dict]) -> dict:
        return await self._bulk_upsert(REVIEWS, reviews)

    async def save_youtube_videos(self, videos: list[dict]) -> dict:
        return await self._bulk_upsert(YOUTUBE_VIDEOS, videos)

    async def save_youtube_comments(self, comments: list[dict]) -> dict:
        return await self._bulk_upsert(YOUTUBE_COMMENTS, comments)

    async def save_social_users(self, users: list[dict]) -> dict:
        return await self._bulk_upsert(SOCIAL_USERS, users)

    async def save_news_mentions(self, mentions: list[dict]) -> dict:
        return await self._bulk_upsert(NEWS_MENTIONS, mentions)

    # Collections already saved by name above; any other non-empty key
    # split_records returns (instagram_posts, twitter_comments, a future
    # platform's own "<platform>_posts"/"<platform>_comments", ...) is saved
    # generically below instead of needing its own save_* method here.
    _NAMED_COLLECTIONS = frozenset({PRODUCTS, RETAILERS, REVIEWS, YOUTUBE_VIDEOS, YOUTUBE_COMMENTS,
                                    SOCIAL_USERS, NEWS_MENTIONS})

    async def save_scraped_data(self, records: list[SocialMentionRecord | dict]) -> dict:
        """Split normalized records and upsert all collections.
        Returns per-collection counts; raises only on connection-level errors."""
        await self.ensure_indexes()
        split = split_records(records)
        result = {
            PRODUCTS: await self.save_product(split["products"]),
            RETAILERS: await self.save_retailer(split["retailers"]),
            REVIEWS: await self.save_reviews(split["reviews"]),
        }
        if split["youtube_videos"] or split["youtube_comments"]:
            result[YOUTUBE_VIDEOS] = await self.save_youtube_videos(split["youtube_videos"])
            result[YOUTUBE_COMMENTS] = await self.save_youtube_comments(split["youtube_comments"])
        if split["social_users"]:
            result[SOCIAL_USERS] = await self.save_social_users(split["social_users"])
        if split.get("news_mentions"):
            result[NEWS_MENTIONS] = await self.save_news_mentions(split["news_mentions"])
        for name, docs in split.items():
            if name in self._NAMED_COLLECTIONS or not docs:
                continue
            result[name] = await self._bulk_upsert(name, docs)
        _log.info("event=collections_saved summary=%s", result)
        return result


__all__ = [
    "CollectionsRepository",
    "PRODUCTS",
    "REVIEWS",
    "RETAILERS",
    "YOUTUBE_VIDEOS",
    "YOUTUBE_COMMENTS",
    "SOCIAL_USERS",
    "INSTAGRAM_POSTS",
    "INSTAGRAM_COMMENTS",
    "TWITTER_POSTS",
    "TWITTER_COMMENTS",
    "NEWS_MENTIONS",
    "PyMongoError",
]
