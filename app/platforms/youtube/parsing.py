from __future__ import annotations

import calendar
import html
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.platforms.common import clean_text, sha_hash

_HASHTAG_RE = re.compile(r"#([A-Za-z0-9_]+)")
# Suffixes YouTube uses for abbreviated counts; the Indian locale (en-IN)
# writes e.g. "52.3 lakh subscribers" and "1.2 crore views".
_COMPACT_NUM_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(lakh|lac|crore|cr|[KMB])?\b", re.I)
_COMPACT_MULT = {
    "K": 1_000,
    "M": 1_000_000,
    "B": 1_000_000_000,
    "LAKH": 100_000,
    "LAC": 100_000,
    "CRORE": 10_000_000,
    "CR": 10_000_000,
}
_REL_TIME_RE = re.compile(
    r"(\d+)\s+(second|minute|hour|day|week|month|year)s?\s+ago",
    re.I,
)
_SORT_SP = {
    "relevance": None,
    "date": "CAI=",
    "viewCount": "CAM=",
    "rating": "CAE=",
}
_MARKETPLACE_REGION = {
    "in": "IN",
    "com": "US",
    "co.uk": "GB",
    "ca": "CA",
    "com.au": "AU",
    "de": "DE",
    "fr": "FR",
    "jp": "JP",
}


def to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_compact_count(raw: Any) -> int | None:
    """Parse YouTube display counts like ``'125K'``, ``'1.4M views'``,
    ``'3,421'`` and Indian-locale ``'52.3 lakh subscribers'``."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return int(raw)
    text = str(raw).replace("\xa0", " ").strip()
    if not text:
        return None
    m = _COMPACT_NUM_RE.search(text)
    if not m:
        return None
    try:
        num = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    mult = _COMPACT_MULT.get((m.group(2) or "").upper(), 1)
    return int(round(num * mult))


_ISO_DURATION_RE = re.compile(
    r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?$", re.I
)


def duration_seconds(value: Any) -> int | None:
    """ISO-8601 (``'PT12M37S'``, ``'PT757S'``), ``'12:37'`` or seconds -> seconds."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    m = _ISO_DURATION_RE.match(text)
    if m and any(m.groups()):
        d, h, mi, s = (float(g) if g else 0.0 for g in m.groups())
        return int(round(d * 86_400 + h * 3_600 + mi * 60 + s))
    secs = parse_timestamp(text)
    return int(secs) if secs is not None else None


def format_duration(seconds: int | None) -> str | None:
    """757 -> ``'12:37'``; 3725 -> ``'1:02:05'`` (as YouTube shows it)."""
    if seconds is None:
        return None
    h, rem = divmod(int(seconds), 3_600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _months_before(ref: date, months: int) -> date:
    """``ref`` minus ``months`` calendar months; the day is clamped to the
    target month's length (May 31 - 3 months = Feb 28/29)."""
    total = ref.year * 12 + (ref.month - 1) - months
    year, month = divmod(total, 12)
    month += 1
    return date(year, month, min(ref.day, calendar.monthrange(year, month)[1]))


def parse_relative_date(text: str | None, reference: date | None = None) -> str | None:
    """Convert YouTube relative/display dates (e.g. ``'2 months ago'``,
    ``'Jun 15, 2026'``) into an ISO ``YYYY-MM-DD`` date string."""
    if not text:
        return None
    s = re.sub(r"(?i)^\s*(streamed|premiered)\s+", "", str(text).strip())
    s = re.sub(r"\s*\(edited\)\s*$", "", s, flags=re.I)
    ref = reference or datetime.now(timezone.utc).date()

    m = _REL_TIME_RE.search(s)
    if m:
        n = int(m.group(1))
        unit = m.group(2).lower()
        # Calendar-aware for months/years ("2 months ago" on Mar 31 is
        # Jan 31, not 60 days back), so dates near a range boundary land on
        # the right side of it.
        if unit == "month":
            return _months_before(ref, n).isoformat()
        if unit == "year":
            return _months_before(ref, 12 * n).isoformat()
        days = {"second": 0, "minute": 0, "hour": 0, "day": n, "week": n * 7}[unit]
        return (ref - timedelta(days=days)).isoformat()

    for fmt in ("%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def search_sort_param(order: str | None) -> str | None:
    return _SORT_SP.get(order or "relevance")


def extract_video_id_from_url(url: str | None) -> str | None:
    if not url:
        return None
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    if qs.get("v"):
        return qs["v"][0]
    m = re.search(r"/(?:shorts|embed|live)/([A-Za-z0-9_-]{6,})", parsed.path)
    return m.group(1) if m else None


def extract_comment_id_from_url(url: str | None, *, fallback_parts: tuple[Any, ...] = ()) -> str:
    if url:
        qs = parse_qs(urlparse(url).query)
        if qs.get("lc"):
            return qs["lc"][0]
    return "gen:" + sha_hash(*fallback_parts)


def unescape_text(value: str | None) -> str | None:
    if value is None:
        return None
    return clean_text(html.unescape(str(value)))


def best_thumbnail(thumbnails: dict[str, Any] | None) -> str | None:
    if not isinstance(thumbnails, dict):
        return None
    for key in ("maxres", "standard", "high", "medium", "default"):
        entry = thumbnails.get(key)
        if isinstance(entry, dict) and entry.get("url"):
            return str(entry["url"])
    return None


def extract_hashtags(text: str | None, tags: list[str] | None = None) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in _HASHTAG_RE.findall(text or ""):
        low = match.lower()
        if low not in seen:
            seen.add(low)
            found.append(f"#{match}")
    for tag in tags or []:
        t = str(tag).strip()
        if t.startswith("#") and len(t) > 1:
            low = t[1:].lower()
            if low not in seen:
                seen.add(low)
                found.append(t)
    return found


def extract_username(url_or_handle: str | None) -> str | None:
    if not url_or_handle:
        return None
    s = str(url_or_handle).strip()
    m = re.search(r"/@([A-Za-z0-9_.-]+)", s)
    if m:
        return f"@{m.group(1)}"
    if s.startswith("@") and len(s) > 1:
        return s
    return None


def infer_region_code(marketplace: str | None, fallback: str | None = None) -> str | None:
    if fallback:
        code = fallback.strip().upper()
        if len(code) == 2 and code.isalpha():
            return code
    mp = (marketplace or "").strip().lower()
    if not mp or mp in ("youtube.com", "www.youtube.com", "instagram.com", "twitter.com", "x.com", "facebook.com"):
        return None
    if mp.endswith("/in") or ".in" in mp:
        return "IN"
    if mp.endswith(".co.uk"):
        return "GB"
    if mp.endswith(".com.au"):
        return "AU"
    if mp.endswith(".ca"):
        return "CA"
    if mp.endswith(".com") or "walmart" in mp or "bestbuy" in mp:
        return "US"
    for suffix, code in _MARKETPLACE_REGION.items():
        if mp.endswith(f".{suffix}"):
            return code
    return None


def build_search_query(
    product_name: str | None,
    brand: str | None = None,
    keywords: list[str] | None = None,
) -> str:
    """Build a concise YouTube search query for a scraped product.

    Long e-commerce titles (e.g. ``"Phone X | 5G | 128GB | ..."``) hurt
    YouTube search recall, so trim trailing pipe/parenthetical specs when
    needed and prepend ``brand`` only if not already present.
    """
    raw = clean_text(product_name) or ""
    if raw:
        # Take primary segment before pipe/long parenthetical spec dumps.
        head = re.split(r"\s*\|\s*", raw, maxsplit=1)[0].strip()
        if len(head) >= 6:
            raw = head
        if len(raw) > 90:
            raw = " ".join(raw.split()[:10])
    parts: list[str] = []
    if brand:
        b = clean_text(brand)
        if b and b.lower() not in raw.lower():
            parts.append(b)
    if raw:
        parts.append(raw)
    if not parts and keywords:
        parts.extend(k for k in keywords if k)
    return " ".join(parts).strip()


def parse_video_item(item: dict[str, Any]) -> dict[str, Any]:
    vid = str(item.get("id") or "")
    snippet = item.get("snippet") or {}
    stats = item.get("statistics") or {}
    content = item.get("contentDetails") or {}
    channel_id = snippet.get("channelId")
    thumbnails = snippet.get("thumbnails") or {}
    tags = [str(t).strip() for t in (snippet.get("tags") or []) if str(t).strip()]
    return {
        "video_id": vid,
        "title": unescape_text(snippet.get("title")),
        "description": unescape_text(snippet.get("description")),
        "url": f"https://www.youtube.com/watch?v={vid}" if vid else None,
        "channel_id": channel_id,
        "channel_title": unescape_text(snippet.get("channelTitle")),
        "channel_url": f"https://www.youtube.com/channel/{channel_id}" if channel_id else None,
        "channel_username": None,
        "channel_avatar": None,
        "channel_subscribers": None,
        "channel_verified": None,
        "channel_country": None,
        "published_at": snippet.get("publishedAt"),
        "duration": content.get("duration"),
        "tags": tags,
        "category_id": snippet.get("categoryId"),
        "default_language": snippet.get("defaultLanguage") or snippet.get("defaultAudioLanguage"),
        "thumbnail_url": best_thumbnail(thumbnails),
        "thumbnails": thumbnails,
        "view_count": to_int(stats.get("viewCount")),
        "like_count": to_int(stats.get("likeCount")),
        "comment_count": to_int(stats.get("commentCount")),
        "favorite_count": to_int(stats.get("favoriteCount")),
    }


def _parse_single_comment(
    comment_obj: dict[str, Any],
    video_id: str,
    *,
    parent_comment_id: str | None = None,
    reply_count: int = 0,
) -> dict[str, Any]:
    cid = str(comment_obj.get("id") or "")
    sn = comment_obj.get("snippet") or {}
    author_ch = (sn.get("authorChannelId") or {}).get("value")
    raw_text = sn.get("textOriginal") if sn.get("textOriginal") is not None else sn.get("textDisplay")
    return {
        "comment_id": cid,
        "video_id": video_id,
        "parent_comment_id": parent_comment_id,
        "is_reply": parent_comment_id is not None,
        "author_name": unescape_text(sn.get("authorDisplayName")),
        "author_channel_id": author_ch,
        "author_channel_url": sn.get("authorChannelUrl"),
        "author_profile_image_url": sn.get("authorProfileImageUrl"),
        "text": unescape_text(raw_text),
        "like_count": to_int(sn.get("likeCount")) or 0,
        "reply_count": reply_count,
        "published_at": sn.get("publishedAt"),
        "published_relative": None,
        "updated_at": sn.get("updatedAt"),
        "url": f"https://www.youtube.com/watch?v={video_id}&lc={cid}" if video_id and cid else None,
    }


def parse_comment_thread(
    thread: dict[str, Any],
    video_id: str,
    *,
    include_replies: bool = True,
) -> list[dict[str, Any]]:
    snippet = thread.get("snippet") or {}
    top_obj = snippet.get("topLevelComment") or {}
    if not top_obj:
        return []
    total_replies = to_int(snippet.get("totalReplyCount")) or 0
    top = _parse_single_comment(
        top_obj,
        video_id,
        parent_comment_id=None,
        reply_count=total_replies,
    )
    out = [top]
    if include_replies:
        replies = (thread.get("replies") or {}).get("comments") or []
        for rep in replies:
            if isinstance(rep, dict) and rep.get("id"):
                out.append(
                    _parse_single_comment(
                        rep,
                        video_id,
                        parent_comment_id=top["comment_id"],
                        reply_count=0,
                    )
                )
    return out


def parse_reply_item(item: dict[str, Any], video_id: str, parent_comment_id: str) -> dict[str, Any]:
    """One reply from ``comments.list?parentId=...`` (Data API), in the same
    shape as the replies ``parse_comment_thread`` returns."""
    return _parse_single_comment(item, video_id, parent_comment_id=parent_comment_id, reply_count=0)


def normalize_pw_video(
    video_id: str,
    raw: dict[str, Any],
    *,
    fallback_title: str | None = None,
) -> dict[str, Any]:
    """Normalize Playwright-extracted YouTube watch-page payload into the
    same video shape produced by ``parse_video_item``."""
    channel_url = raw.get("channel_url")
    if channel_url and str(channel_url).startswith("/"):
        channel_url = "https://www.youtube.com" + str(channel_url)
    channel_id = raw.get("channel_id")
    if not channel_id and channel_url:
        m = re.search(r"/channel/([^/?#]+)|/(@[^/?#]+)", channel_url)
        if m:
            channel_id = m.group(1) or m.group(2)

    title = unescape_text(raw.get("title") or fallback_title)
    desc = unescape_text(raw.get("description"))
    pub_raw = raw.get("published_at")
    pub_iso = pub_raw if (pub_raw and re.match(r"^\d{4}-\d{2}-\d{2}", str(pub_raw))) else parse_relative_date(pub_raw)
    thumb = raw.get("thumbnail_url") or (f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg" if video_id else None)
    tags = [str(t).strip() for t in (raw.get("tags") or []) if str(t).strip()]

    return {
        "video_id": video_id,
        "title": title,
        "description": desc,
        "url": f"https://www.youtube.com/watch?v={video_id}" if video_id else None,
        "channel_id": channel_id,
        "channel_title": unescape_text(raw.get("channel_title")),
        "channel_url": channel_url,
        "channel_username": extract_username(channel_url),
        "channel_avatar": raw.get("channel_avatar"),
        "channel_subscribers": parse_compact_count(raw.get("channel_subscribers")),
        "channel_verified": raw.get("channel_verified"),
        "channel_country": None,
        "published_at": pub_iso,
        "duration": raw.get("duration"),
        "tags": tags,
        "category_id": raw.get("category_id"),
        "default_language": raw.get("default_language"),
        "thumbnail_url": thumb,
        "thumbnails": {"high": {"url": thumb}} if thumb else {},
        "view_count": parse_compact_count(raw.get("view_count")),
        "like_count": parse_compact_count(raw.get("like_count")),
        "comment_count": parse_compact_count(raw.get("comment_count")),
        "favorite_count": None,
    }


def normalize_pw_comment(
    video_id: str,
    raw: dict[str, Any],
    *,
    parent_comment_id: str | None = None,
    reply_count: int = 0,
) -> dict[str, Any]:
    """Normalize Playwright-extracted comment DOM data into ``parse_comment_thread`` shape."""
    author = unescape_text(raw.get("author_name"))
    text = unescape_text(raw.get("text"))
    pub_text = raw.get("published_text")
    pub_iso = parse_relative_date(pub_text)
    href = raw.get("permalink")
    if href and str(href).startswith("/"):
        href = "https://www.youtube.com" + str(href)
    cid = extract_comment_id_from_url(
        href,
        fallback_parts=(video_id, parent_comment_id or "", author or "", pub_text or "", text or ""),
    )
    ch_url = raw.get("author_channel_url")
    if ch_url and str(ch_url).startswith("/"):
        ch_url = "https://www.youtube.com" + str(ch_url)
    ch_id = None
    if ch_url:
        m = re.search(r"/channel/([^/?#]+)|/(@[^/?#]+)", ch_url)
        if m:
            ch_id = m.group(1) or m.group(2)

    return {
        "comment_id": cid,
        "video_id": video_id,
        "parent_comment_id": parent_comment_id,
        "is_reply": parent_comment_id is not None,
        "author_name": author,
        "author_channel_id": ch_id,
        "author_channel_url": ch_url,
        "author_profile_image_url": raw.get("author_avatar"),
        "text": text,
        "like_count": parse_compact_count(raw.get("like_count")) or 0,
        "reply_count": reply_count,
        "published_at": pub_iso,
        "published_relative": pub_text,
        "updated_at": None,
        "url": href or (f"https://www.youtube.com/watch?v={video_id}" if video_id else None),
    }


def _abs_youtube_url(url: str | None) -> str | None:
    if url and str(url).startswith("/"):
        return "https://www.youtube.com" + str(url)
    return url


def normalize_innertube_comment(video_id: str, raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a comment read from YouTube's InnerTube ``next`` endpoint
    (``commentEntityPayload``) into the ``parse_comment_thread`` shape."""
    cid = str(raw.get("comment_id") or "")
    parent = raw.get("parent_comment_id") or None
    text = unescape_text(raw.get("text"))
    author = unescape_text(raw.get("author_name"))
    pub_text = raw.get("published_text")
    if not cid:
        cid = "gen:" + sha_hash(video_id, parent or "", author or "", pub_text or "", text or "")
    return {
        "comment_id": cid,
        "video_id": video_id,
        "parent_comment_id": parent,
        "is_reply": parent is not None,
        "author_name": author,
        "author_channel_id": raw.get("author_channel_id"),
        "author_channel_url": _abs_youtube_url(raw.get("author_channel_url")),
        "author_profile_image_url": raw.get("author_avatar"),
        "author_verified": raw.get("author_verified"),
        "author_is_creator": raw.get("author_is_creator"),
        "text": text,
        "like_count": parse_compact_count(raw.get("like_count")) or 0,
        "reply_count": parse_compact_count(raw.get("reply_count")) or 0,
        "published_at": parse_relative_date(pub_text),
        "published_relative": pub_text,
        "updated_at": None,
        "url": (
            f"https://www.youtube.com/watch?v={video_id}&lc={cid}"
            if video_id and not cid.startswith("gen:")
            else (f"https://www.youtube.com/watch?v={video_id}" if video_id else None)
        ),
    }


# ── transcripts ─────────────────────────────────────────────────────────────

def parse_timestamp(text: str | None) -> float | None:
    """``'1:02:03'`` / ``'4:05'`` / ``'7'`` -> seconds."""
    if not text:
        return None
    parts = str(text).strip().split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    total = 0.0
    for n in nums:
        total = total * 60 + n
    return total


def _track_summary(tracks: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [
        {
            "language_code": t.get("language_code"),
            "name": t.get("name"),
            "is_auto_generated": t.get("kind") == "asr",
        }
        for t in tracks or []
        if isinstance(t, dict)
    ]


def empty_transcript(
    reason: str,
    error: str | None = None,
    caption_tracks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "available": False,
        "reason": reason,
        "source": "youtube_transcript_panel",
        "language": None,
        "is_auto_generated": None,
        "available_languages": _track_summary(caption_tracks),
        "segment_count": 0,
        "text": None,
    }
    if error:
        out["error"] = error
    return out


def build_transcript(
    raw_segments: list[dict[str, Any]],
    caption_tracks: list[dict[str, Any]] | None,
    language_label: str | None = None,
) -> dict[str, Any]:
    """Build the transcript block from transcript-panel segments
    (``{"start": "0:05", "text": "..."}``)."""
    segments: list[dict[str, Any]] = []
    for seg in raw_segments or []:
        text = clean_text(seg.get("text"))
        if not text:
            continue
        start = (seg.get("start") or "").strip() or None
        segments.append({"start": start, "start_seconds": parse_timestamp(start), "text": text})
    if not segments:
        return empty_transcript("transcript_panel_empty", None, caption_tracks)

    tracks = [t for t in caption_tracks or [] if isinstance(t, dict)]
    # The panel opens on the video's default track; match it by its label when
    # the footer shows one, otherwise prefer a manual track, then the first.
    track = None
    if language_label:
        track = next((t for t in tracks if t.get("name") and t["name"].lower() == language_label.lower()), None)
    if track is None:
        track = next((t for t in tracks if t.get("kind") != "asr"), None) or (tracks[0] if tracks else None)

    auto = None
    if language_label and "auto-generated" in language_label.lower():
        auto = True
    elif track is not None:
        auto = track.get("kind") == "asr"

    return {
        "available": True,
        "reason": None,
        "source": "youtube_transcript_panel",
        "language": (track or {}).get("language_code"),
        "language_label": language_label or (track or {}).get("name"),
        "is_auto_generated": auto,
        "available_languages": _track_summary(tracks),
        "segment_count": len(segments),
        "text": " ".join(s["text"] for s in segments),
    }

