"""Turn review/comment documents from any platform into one input shape.

Mapping is per *collection*, not per platform: every e-commerce platform
already lands in the unified ``reviews`` collection, and every social
platform's comments in ``<platform>_comments``. Nothing here is
platform-specific sentiment logic.
"""

from __future__ import annotations

import hashlib
import html
import math
import re
from dataclasses import dataclass

from app.platforms.categories import is_social_platform
from app.sentiment import PROMPT_VERSION

REVIEWS = "reviews"


@dataclass(frozen=True)
class SourceSpec:
    collection: str
    text_fields: tuple[str, ...]   # joined in order (e.g. title + body)
    rating_field: str | None
    product_field: str | None      # product the item is about, if any
    parent_field: str | None       # post / video the comment belongs to
    review_id_field: str


_SPECS = {
    REVIEWS: SourceSpec(REVIEWS, ("title", "review_text"), "rating", "product_id", None, "review_id"),
    "youtube_comments": SourceSpec("youtube_comments", ("text",), None, "linked_product_id", "video_id", "comment_id"),
}


def spec_for(collection: str) -> SourceSpec:
    spec = _SPECS.get(collection)
    if spec is not None:
        return spec
    if collection.endswith("_comments"):  # instagram_comments, twitter_comments, future ones
        return SourceSpec(collection, ("text",), None, "linked_product_id", "post_id", "comment_id")
    raise ValueError(f"no sentiment source mapping for collection '{collection}'")


def collections_for_platform(platform: str | None) -> list[str]:
    """Collections a job on ``platform`` writes reviews/comments to. An
    e-commerce job may also carry YouTube enrichment, tagged with the same
    job id, so its comments are included (an empty query costs one index hit)."""
    p = (platform or "").strip().lower()
    if p == "google_news":
        return []  # articles, not reviews: has its own classifier
    if p == "youtube":
        return ["youtube_comments"]
    if is_social_platform(p):
        return [f"{p}_comments"]
    return [REVIEWS, "youtube_comments"]


def source_collections() -> list[str]:
    """Collections the sentiment job reads (for the job-scoping index)."""
    return [REVIEWS, "youtube_comments", "instagram_comments", "twitter_comments"]


# ── text ─────────────────────────────────────────────────────────────────

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[^\W_]", re.UNICODE)


def clean_text(value) -> str:
    if not isinstance(value, str):
        return ""
    text = html.unescape(_TAG_RE.sub(" ", value))
    return _WS_RE.sub(" ", text).strip()


def has_signal(text: str) -> bool:
    """Letters/digits in any script, or emoji/symbols (which carry sentiment)."""
    return bool(text) and (bool(_WORD_RE.search(text)) or any(ord(c) > 0x2100 for c in text))


def truncate(text: str, max_chars: int) -> str:
    """Keep the start and the end: reviews often state the verdict last."""
    if len(text) <= max_chars:
        return text
    head = int(max_chars * 0.7)
    tail = max(0, max_chars - head - 3)
    return text[:head].rstrip() + " … " + text[-tail:].lstrip() if tail else text[:max_chars]


def combine(parts: list[str]) -> str:
    """Join title and body, skipping a title the body already starts with."""
    out: list[str] = []
    for p in parts:
        if not p:
            continue
        if out and p.lower().startswith(out[-1].lower().rstrip(".!? ")):
            out[-1] = p
        else:
            out.append(p)
    if not out:
        return ""
    return ". ".join([s.rstrip(". ") for s in out[:-1]] + [out[-1]])


# ── rating ───────────────────────────────────────────────────────────────

def normalize_rating(value) -> tuple[float | None, str | None, float | None]:
    """Return ``(raw, display, norm)``: e.g. ``(4.0, "4/5", 0.8)``. The scale
    is inferred (<=5, <=10, <=100); every current connector uses 1-5."""
    try:
        raw = float(value)
    except (TypeError, ValueError):
        return None, None, None
    if math.isnan(raw) or raw <= 0:
        return None, None, None
    scale = 5 if raw <= 5 else 10 if raw <= 10 else 100 if raw <= 100 else None
    if scale is None:
        return None, None, None
    return raw, f"{raw:g}/{scale}", round(raw / scale, 3)


def label_from_rating(norm: float) -> str:
    if norm >= 0.7:
        return "positive"
    if norm <= 0.4:
        return "negative"
    return "neutral"


# ── normalized input ─────────────────────────────────────────────────────

@dataclass
class ReviewInput:
    source_id: str
    collection: str
    platform: str | None
    product_id: str | None
    parent_id: str | None
    review_id: str | None
    tenant_id: str | None
    project_id: str | None
    language: str | None
    text: str
    rating_raw: float | None
    rating_display: str | None
    rating_norm: float | None
    input_hash: str

    @property
    def product_key(self) -> str | None:
        return f"{self.platform}:{self.product_id}" if self.platform and self.product_id else None


def input_hash(text: str, rating_norm: float | None) -> str:
    """Identity of what the LLM is asked: same text + rating + prompt version
    = same answer, so it is never paid for twice. Changing provider/model does
    not change it (use the reprocess task with force=True for that)."""
    basis = f"{PROMPT_VERSION}|{rating_norm if rating_norm is not None else '-'}|{text.lower()}"
    return hashlib.sha256(basis.encode()).hexdigest()


def normalize(doc: dict, spec: SourceSpec, max_chars: int) -> ReviewInput | None:
    source_id = doc.get("_id")
    if source_id is None:
        return None
    text = truncate(combine([clean_text(doc.get(f)) for f in spec.text_fields]), max_chars)
    if not has_signal(text):
        text = ""
    raw, display, norm = normalize_rating(doc.get(spec.rating_field)) if spec.rating_field else (None, None, None)
    rid = doc.get(spec.review_id_field)
    return ReviewInput(
        source_id=str(source_id),
        collection=spec.collection,
        platform=doc.get("platform"),
        product_id=(str(doc[spec.product_field]) if spec.product_field and doc.get(spec.product_field) else None),
        parent_id=(str(doc[spec.parent_field]) if spec.parent_field and doc.get(spec.parent_field) else None),
        review_id=str(rid) if rid is not None else None,
        tenant_id=doc.get("tenant_id"),
        project_id=doc.get("project_id"),
        language=doc.get("language"),
        text=text,
        rating_raw=raw,
        rating_display=display,
        rating_norm=norm,
        input_hash=input_hash(text, norm),
    )


def projection(spec: SourceSpec) -> dict:
    fields = {"platform", "tenant_id", "project_id", "language", spec.review_id_field, *spec.text_fields}
    for f in (spec.rating_field, spec.product_field, spec.parent_field):
        if f:
            fields.add(f)
    return {f: 1 for f in fields}


def triage(inp: ReviewInput) -> dict | None:
    """Results that need no LLM: no text at all. None = send to the LLM."""
    if inp.text:
        return None
    if inp.rating_norm is None:
        return {"sentiment": "unclassified", "method": "empty", "confidence": None}
    return {"sentiment": label_from_rating(inp.rating_norm), "method": "rating_only", "confidence": None}
