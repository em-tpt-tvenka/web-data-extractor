from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.platforms.common import clean_text, sha_hash

_HASHTAG_RE = re.compile(r"#([A-Za-z0-9_]+)")
_COMPACT_NUM_RE = re.compile(r"([\d,.]+)\s*([KMB])?\b", re.I)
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
    """Parse YouTube display counts like ``'125K'``, ``'1.4M views'``, ``'3,421'``."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return int(raw)
    text = str(raw).strip()
    if not text:
        return None
    m = _COMPACT_NUM_RE.search(text)
    if not m:
        return None
    try:
        num = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    suffix = (m.group(2) or "").upper()
    mult = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(suffix, 1)
    return int(round(num * mult))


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
        days = {
            "second": 0,
            "minute": 0,
            "hour": 0,
            "day": n,
            "week": n * 7,
            "month": n * 30,
            "year": n * 365,
        }[unit]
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
        "updated_at": None,
        "url": href or (f"https://www.youtube.com/watch?v={video_id}" if video_id else None),
    }

