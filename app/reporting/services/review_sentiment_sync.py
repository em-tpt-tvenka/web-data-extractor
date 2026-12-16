"""Populate ``report_review_sentiments`` straight from a scrape job's own
records, using the same lexicon sentiment/aspect/complaint classifiers
``ReportDataService.fetch()`` uses -- computed right when a job finishes,
instead of waiting for someone to later request an (LLM) report. Platform-
agnostic: works the same for an e-commerce review record and for a social
post + its embedded comments/replies, since both share the
``SocialMentionRecord`` shape."""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any

from app.core.logging import get_logger
from app.platforms.categories import RECORD_TYPE_LISTING
from app.reporting import AGGREGATION_VERSION
from app.reporting.nlp.aspect_extractor import extract_aspects, extract_complaints
from app.reporting.nlp.sentiment_classifier import classify
from app.reporting.repositories.review_sentiment_repository import ReviewSentimentRepository
from app.reporting.schemas.review_sentiment import ReviewSentiment
from app.reporting.utils.report_helpers import now_iso, parse_review_date

_log = get_logger("reporting.sentiment_sync")


def _brand_of(d: dict) -> str | None:
    brands = [b.get("brand_name") for b in (d.get("entities") or {}).get("brands") or [] if b.get("brand_name")]
    return brands[0] if brands else None


def _product_id_of(d: dict) -> str | None:
    products = (d.get("entities") or {}).get("products") or []
    pe = products[0] if products and isinstance(products[0], dict) else {}
    src = d.get("source") or {}
    # Deliberately no fallback to src["source_item_id"]: that's the post's own
    # id, not a product id, and using it here would pollute per-product
    # aggregation views with pseudo-products that are really just posts.
    return pe.get("product_id") or src.get("parent_item_id")


_VALID_LABELS = {"positive", "negative", "mixed", "neutral", "unclassified"}


def _hash(*parts: Any) -> str:
    return hashlib.sha256("|".join("" if p is None else str(p) for p in parts).encode()).hexdigest()


def _platform_label(sentiment: Any) -> str | None:
    """A label the platform's own classifier already put on the item, e.g.
    YouTube's ``{"label": "positive", "score": ...}`` (its emoji / slang /
    Telugu / Hindi-aware classifier). Reusing it keeps one comment's label the
    same in every collection instead of recomputing a different one."""
    label = sentiment.get("label") if isinstance(sentiment, dict) else sentiment
    return label if isinstance(label, str) and label in _VALID_LABELS else None


def _row(
    *, row_id: str, review_id: str, record: dict, text: str | None,
    rating: Any, review_date: Any, language: str | None, computed_at: str,
    label: str | None = None,
) -> ReviewSentiment | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        rating = float(rating) if rating is not None else None
    except (TypeError, ValueError):
        rating = None
    sentiment = label or classify(rating, text)
    source = record.get("source") or {}
    tenant = record.get("tenant") or {}
    taxonomy = record.get("taxonomy") or {}
    d = parse_review_date(review_date)
    return ReviewSentiment(
        _id=row_id,
        review_id=review_id,
        tenant_id=tenant.get("tenant_id"),
        project_id=tenant.get("project_id"),
        platform=source.get("platform"),
        product_id=_product_id_of(record),
        brand=_brand_of(record),
        category=taxonomy.get("category"),
        rating=rating,
        sentiment=sentiment,
        aspects=extract_aspects(text, sentiment),
        complaints=extract_complaints(text, sentiment),
        review_date=d.isoformat() if d else None,
        language=language,
        aggregation_version=AGGREGATION_VERSION,
        computed_at=computed_at,
    )


def _embedded_rows(record: dict, record_id: str, items: list[dict], computed_at: str) -> list[ReviewSentiment]:
    rows: list[ReviewSentiment] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        text = item.get("review_text") or item.get("text") or item.get("reply_text")
        author = item.get("reviewer_name") or item.get("reply_author_name") or item.get("reply_author_username")
        posted = item.get("posted_date") or item.get("posted_at")
        # Content-hashed, not positional (len(rows)): a positional id mints a
        # different synthetic id every re-scrape of the same comment, so
        # upserts never converge and report_review_sentiments accumulates
        # orphaned duplicate rows instead of updating in place. Mirrors
        # collection_splitter.py's own embedded-review fallback id pattern.
        review_id = str(
            item.get("review_id") or item.get("reply_id")
            or "gen:" + _hash(record_id, author, posted, item.get("rating"), text)
        )
        row = _row(
            row_id=f"{record_id}:{review_id}", review_id=review_id, record=record,
            text=text, rating=item.get("rating"),
            review_date=posted,
            language=item.get("language"), computed_at=computed_at,
            label=_platform_label(item.get("sentiment")),
        )
        if row is not None:
            rows.append(row)
        rows.extend(_embedded_rows(record, record_id, item.get("replies") or [], computed_at))
    return rows


def rows_for_records(records: list[dict]) -> list[ReviewSentiment]:
    rows: list[ReviewSentiment] = []
    computed_at = now_iso()
    for record in records:
        if (record.get("quality") or {}).get("status") == "rejected":
            continue
        record_id = record.get("_id")
        if not record_id:
            continue

        try:
            if record.get("record_type") != RECORD_TYPE_LISTING:
                content = record.get("content") or {}
                metrics = record.get("metrics") or {}
                # YouTube: the post text is the video description, already
                # labelled by YouTube's classifier in sentiment_summary.
                # (With no description the mapper uses the title as the text.)
                summary = record.get("sentiment_summary") or {}
                if content.get("text") and content.get("text") == content.get("title"):
                    summary = {"description_sentiment": summary.get("title_sentiment")}
                row = _row(
                    row_id=f"{record_id}:post", review_id=str(record_id), record=record,
                    text=content.get("text"), rating=(metrics.get("rating") or {}).get("value"),
                    review_date=(record.get("source") or {}).get("published_at"),
                    language=content.get("language"), computed_at=computed_at,
                    label=_platform_label(content.get("sentiment") or summary.get("description_sentiment")),
                )
                if row is not None:
                    rows.append(row)

            rows.extend(_embedded_rows(record, record_id, record.get("reviews") or [], computed_at))
        except Exception as exc:
            # An unexpected shape in one record (e.g. "entities" not a dict)
            # must not discard every other record's sentiment rows -- skip
            # just this one, logged with its id so it's diagnosable.
            _log.error("event=review_sentiment_row_failed record_id=%s error=%s", record_id, exc)
    return rows


async def sync_records(records: list[dict]) -> int:
    """Upsert sentiment rows for the given (already-normalized, .to_mongo())
    record dicts. Safe to call with an empty/None list. Never raises -- a
    failure here must not fail the scrape job it rides along with."""
    if not records:
        return 0
    try:
        # CPU-bound (regex/lexicon sentiment + aspect/complaint extraction,
        # once per post and once per comment/reply -- up to thousands of
        # times for a large job) -- offloaded off the event loop, matching
        # how export_records is already offloaded for the same reason.
        rows = await asyncio.to_thread(rows_for_records, records)
        if not rows:
            return 0
        written = await ReviewSentimentRepository().upsert_many(rows)
        _log.info("event=review_sentiments_synced rows=%d written=%d", len(rows), written)
        return written
    except Exception as exc:
        _log.exception("event=review_sentiments_sync_failed error=%s", exc)
        return 0
