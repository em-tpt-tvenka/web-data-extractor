"""Retrieve and normalize scraped social posts (Instagram/Twitter) and videos
(YouTube) for the engagement/channel-mix/influencer-voice analytics domain.

Reads ``instagram_posts``/``twitter_posts``/``youtube_videos`` (read-only).
Mirrors ``price_data_service.py``'s ``DataBundle`` pattern. Fetched inside the
existing review-domain ``_build()`` (see ``report_summary_service.py``) --
not a new ``summary_type`` -- since these sections augment the same
competitive-analysis report rather than starting a parallel pipeline.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.core.logging import get_logger
from app.reporting import AGGREGATION_VERSION
from app.reporting.nlp.sentiment_classifier import classify
from app.reporting.repositories.social_data_repository import SocialDataRepository
from app.reporting.schemas.report_request import SummaryFiltersIn
from app.reporting.utils.report_helpers import parse_review_date

_log = get_logger("reporting.social_data")


@dataclass
class SocialDataBundle:
    posts: list[dict] = field(default_factory=list)
    post_count: int = 0
    snapshot_signature: str = ""
    snapshot_meta: dict[str, Any] = field(default_factory=dict)


def _as_int(v: Any) -> int:
    try:
        return int(v) if v is not None else 0
    except (TypeError, ValueError):
        return 0


class SocialDataService:
    def __init__(self) -> None:
        self.repo = SocialDataRepository()

    async def fetch(self, filters: SummaryFiltersIn) -> SocialDataBundle:
        wanted_brands_lc = {b.lower() for b in (filters.brands or [])}
        dr = filters.date_range
        start: date | None = dr.start if dr else None
        end: date | None = dr.end if dr else None

        raw = await self.repo.fetch_posts(filters)
        posts: list[dict] = []
        count = 0
        last_seen_max = ""

        for p in raw:
            count += 1
            ls = p.get("last_scraped_at") or ""
            if isinstance(ls, str) and ls > last_seen_max:
                last_seen_max = ls

            brand = p.get("brand")
            if wanted_brands_lc and (brand or "").lower() not in wanted_brands_lc:
                continue

            d = parse_review_date(p.get("published_at"))
            if (start or end) and d is None:
                continue  # dated filter: undated posts can't be confirmed in range
            if start and d and d < start:
                continue
            if end and d and d > end:
                continue

            text = p.get("text") or p.get("title") or p.get("description") or ""
            # Reclassified locally (not the platform mapper's own lexicon) so
            # every reporting section shares one canonical sentiment source --
            # same reasoning as ReportDataService.fetch() for reviews.
            sentiment = classify(None, text)

            posts.append({
                "platform": p.get("platform"),
                "post_id": p.get("post_id") or p.get("video_id") or str(p.get("_id")),
                "text": text,
                "sentiment": sentiment,
                "rating": None,
                "date": d,
                "brand": brand,
                "like_count": _as_int(p.get("like_count")),
                "comment_count": _as_int(p.get("comment_count")),
                "share_count": _as_int(p.get("share_count")),
                "view_count": _as_int(p.get("view_count")),
                "follower_count": p.get("author_follower_count"),
                "is_influencer": bool(p.get("author_is_influencer")),
                "influencer_tier": p.get("author_influencer_tier"),
                "is_verified": bool(p.get("author_verified")),
            })

        sig_src = (
            f"{filters.model_dump_json()}|{AGGREGATION_VERSION}|"
            f"n={len(posts)}|scan={count}|ls={last_seen_max}"
        )
        signature = "snap:" + hashlib.sha256(sig_src.encode()).hexdigest()[:24]
        _log.info(
            "event=social_data_fetched scanned=%d matched=%d",
            count, len(posts),
        )
        return SocialDataBundle(
            posts=posts,
            post_count=len(posts),
            snapshot_signature=signature,
            snapshot_meta={"scanned_posts": count, "matched_posts": len(posts),
                           "max_last_seen_at": last_seen_max},
        )
