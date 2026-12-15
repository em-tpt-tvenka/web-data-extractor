"""Pure parsing helpers for Instagram (no browser, unit-testable).

Instagram's web app returns the same post in several shapes: REST ``api/v1``
media items, the older GraphQL ``shortcode_media`` nodes and the newer
``xdt_api__v1__*`` GraphQL connections (v1-shaped nodes). Rather than binding to
one response path - which Instagram renames often - media, comments and
profiles are recognised structurally anywhere inside a captured JSON payload.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Iterator

from app.platforms.common import clean_text

BASE_URL = "https://www.instagram.com"

# ── generic JSON walking ────────────────────────────────────────────────────

_MEDIA_HINT_KEYS = ("taken_at", "taken_at_timestamp", "caption", "edge_media_to_caption",
                    "media_type", "like_count", "edge_media_preview_like")


def _is_media(d: dict) -> bool:
    if not isinstance(d, dict) or d.get("carousel_parent_id"):
        return False
    if not (d.get("code") or d.get("shortcode")):
        return False
    return any(k in d for k in _MEDIA_HINT_KEYS)


def iter_media(payload: Any) -> Iterator[dict]:
    """Yield raw media dicts found anywhere in ``payload``. A media dict is not
    descended into, so carousel children are never yielded as posts."""
    stack = [payload]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if _is_media(node):
                yield node
                continue
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(reversed(node))


def _is_comment(d: dict) -> bool:
    if not isinstance(d, dict) or "text" not in d:
        return False
    if not ("created_at" in d or "created_at_utc" in d):
        return False
    return isinstance(d.get("user") or d.get("owner"), dict)


def iter_comments(payload: Any) -> Iterator[dict]:
    """Yield raw comment dicts found anywhere in ``payload`` (top-level comments
    and their inline replies). A reply nested inside its comment's JSON gets
    ``parent_comment_id`` set from that comment when it does not carry one."""
    stack: list[tuple[Any, str | None]] = [(payload, None)]
    while stack:
        node, parent = stack.pop()
        if isinstance(node, dict):
            if _is_comment(node):
                if parent and not node.get("parent_comment_id"):
                    node["parent_comment_id"] = parent
                yield node
                parent = str(node.get("pk") or node.get("id") or "") or parent
            stack.extend((v, parent) for k, v in node.items() if k not in ("user", "owner"))
        elif isinstance(node, list):
            stack.extend((v, parent) for v in reversed(node))


def _is_profile(d: dict) -> bool:
    return (isinstance(d, dict) and bool(d.get("username"))
            and ("follower_count" in d or "edge_followed_by" in d))


def iter_profiles(payload: Any) -> Iterator[dict]:
    """Yield every profile found in ``payload``, normalised."""
    stack = [payload]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if _is_profile(node):
                yield parse_profile(node)
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)


def find_profile(payload: Any, username: str | None = None) -> dict | None:
    """First profile dict (optionally for ``username``) in ``payload``, normalised."""
    stack = [payload]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if _is_profile(node) and (username is None
                                      or str(node["username"]).lower() == username.lower()):
                return parse_profile(node)
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return None


# ── small value helpers ─────────────────────────────────────────────────────

def _int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return parse_count(value)


def _edge_count(d: dict, *keys: str) -> int | None:
    for k in keys:
        v = d.get(k)
        if isinstance(v, dict) and v.get("count") is not None:
            return _int(v["count"])
    return None


def _first(*values):
    """First value that is not None (0 is a real count, not a gap)."""
    for v in values:
        if v is not None:
            return v
    return None


def parse_count(text) -> int | None:
    """'1,234' -> 1234, '12.5K' -> 12500, '3M' -> 3000000; None when unparseable."""
    if text is None:
        return None
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*([kKmMbB])?", str(text))
    if not m:
        return None
    num = float(m.group(1).replace(",", ""))
    mult = {"k": 1e3, "m": 1e6, "b": 1e9}.get((m.group(2) or "").lower(), 1)
    return int(num * mult)


def iso_from_unix(ts) -> str | None:
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _best_image(d: dict) -> str | None:
    cands = ((d.get("image_versions2") or {}).get("candidates")) or []
    if cands:
        best = max(cands, key=lambda c: (c.get("width") or 0) * (c.get("height") or 0))
        return best.get("url")
    res = d.get("display_resources") or []
    if res:
        return max(res, key=lambda r: r.get("config_width") or 0).get("src")
    return d.get("display_url") or d.get("thumbnail_src")


def _best_video(d: dict) -> str | None:
    vers = d.get("video_versions") or []
    if vers:
        return max(vers, key=lambda v: (v.get("width") or 0) * (v.get("height") or 0)).get("url")
    return d.get("video_url")


def _children(d: dict) -> list[dict]:
    if d.get("carousel_media"):
        return list(d["carousel_media"])
    edges = ((d.get("edge_sidecar_to_children") or {}).get("edges")) or []
    return [e.get("node") or {} for e in edges]


# ── posts ───────────────────────────────────────────────────────────────────

def _media_kind(d: dict) -> tuple[str, str]:
    """(media_type, source_type): image|video|carousel and post|reel|carousel."""
    mt = d.get("media_type")
    typename = d.get("__typename") or ""
    product_type = d.get("product_type") or ""
    if mt == 8 or "Sidecar" in typename or d.get("carousel_media") or d.get("edge_sidecar_to_children"):
        return "carousel", "carousel"
    if mt == 2 or d.get("is_video") or "Video" in typename or d.get("video_versions"):
        return "video", "reel" if product_type == "clips" or d.get("clips_metadata") else "post"
    return "image", "post"


def _caption(d: dict) -> str | None:
    cap = d.get("caption")
    if isinstance(cap, dict):
        return clean_text(cap.get("text"))
    if isinstance(cap, str):
        return clean_text(cap)
    edges = ((d.get("edge_media_to_caption") or {}).get("edges")) or []
    if edges:
        return clean_text((edges[0].get("node") or {}).get("text"))
    return None


def _owner(d: dict) -> dict:
    u = d.get("user") or d.get("owner") or {}
    return {
        "id": str(u.get("pk") or u.get("id") or "") or None,
        "username": u.get("username"),
        "full_name": clean_text(u.get("full_name")),
        "is_verified": bool(u.get("is_verified")),
        "profile_pic_url": u.get("profile_pic_url"),
        "follower_count": _first(_int(u.get("follower_count")), _edge_count(u, "edge_followed_by")),
    }


def _tagged_users(d: dict) -> list[str]:
    out: list[str] = []
    for t in ((d.get("usertags") or {}).get("in")) or []:
        name = (t.get("user") or {}).get("username")
        if name:
            out.append(name)
    for e in ((d.get("edge_media_to_tagged_user") or {}).get("edges")) or []:
        name = ((e.get("node") or {}).get("user") or {}).get("username")
        if name:
            out.append(name)
    return list(dict.fromkeys(out))


def _product_tags(d: dict) -> list[dict]:
    """Instagram Shopping tags on the post (and its carousel slides)."""
    out: list[dict] = []
    sources = [d, *_children(d)]
    for src in sources:
        tags = src.get("product_tags")
        items = tags.get("in") if isinstance(tags, dict) else tags
        for t in items or []:
            p = t.get("product") or t
            if not isinstance(p, dict):
                continue
            price = p.get("current_price_amount") or p.get("price")
            out.append({
                "name": clean_text(p.get("name")),
                "url": p.get("external_url") or p.get("product_url"),
                "price": price,
                "currency": p.get("currency"),
                "merchant": (p.get("merchant") or {}).get("username"),
                "product_id": str(p.get("product_id") or p.get("id") or "") or None,
            })
    return [t for t in out if t.get("name") or t.get("url")]


def _location(d: dict) -> dict | None:
    loc = d.get("location")
    if not isinstance(loc, dict) or not loc:
        return None
    return {"name": loc.get("name"), "city": loc.get("city"),
            "lat": loc.get("lat"), "lng": loc.get("lng")}


def parse_media_item(d: dict) -> dict:
    """Normalise one raw media dict (any shape) into the engine's post model."""
    media_type, source_type = _media_kind(d)
    code = d.get("code") or d.get("shortcode")
    images: list[str] = []
    videos: list[str] = []
    for item in [d, *_children(d)]:
        img = _best_image(item)
        vid = _best_video(item)
        if img:
            images.append(img)
        if vid:
            videos.append(vid)
    sponsors = [(s.get("sponsor") or s).get("username") for s in d.get("sponsor_tags") or []
                if isinstance(s, dict)]
    taken = d.get("taken_at") or d.get("taken_at_timestamp")
    pk = d.get("pk") or d.get("id")
    return {
        "post_id": str(pk).split("_")[0] if pk else None,
        "shortcode": code,
        "url": f"{BASE_URL}/{'reel' if source_type == 'reel' else 'p'}/{code}/",
        "media_type": media_type,
        "source_type": source_type,
        "product_type": d.get("product_type"),
        "caption": _caption(d),
        # Id of the caption's own comment object: the one "comment" to drop (M1).
        "caption_pk": ((str(d["caption"].get("pk") or "") or None)
                       if isinstance(d.get("caption"), dict) else None),
        "accessibility_caption": clean_text(d.get("accessibility_caption")),
        "taken_at": iso_from_unix(taken),
        "like_count": _first(_int(d.get("like_count")),
                             _edge_count(d, "edge_media_preview_like", "edge_liked_by")),
        "comment_count": _first(_int(d.get("comment_count")), _edge_count(
            d, "edge_media_to_parent_comment", "edge_media_to_comment", "edge_media_preview_comment")),
        # Shares (sends) and reposts, as Instagram's own media JSON reports them
        # (live-confirmed keys: reshare_count, media_repost_count). A hidden
        # share count (share_count_disabled) is unknown, not zero.
        "share_count": None if d.get("share_count_disabled") else _first(
            *(_int(d.get(k)) for k in ("reshare_count", "share_count", "shares_count"))),
        "repost_count": _first(*(_int(d.get(k)) for k in ("media_repost_count", "repost_count"))),
        "view_count": _first(*(_int(d.get(k)) for k in ("play_count", "ig_play_count", "view_count",
                                                      "video_view_count", "video_play_count"))),
        "owner": _owner(d),
        "images": list(dict.fromkeys(images)),
        "videos": list(dict.fromkeys(videos)),
        "tagged_users": _tagged_users(d),
        "product_tags": _product_tags(d),
        "location": _location(d),
        "is_paid_partnership": bool(d.get("is_paid_partnership")) or bool(sponsors),
        "sponsor_usernames": [s for s in sponsors if s],
        "comments": [parse_comment(c) for c in iter_comments(
            {k: d.get(k) for k in ("comments", "preview_comments", "edge_media_to_parent_comment",
                                   "edge_media_to_comment")})],
    }


def merge_post(base: dict, extra: dict) -> dict:
    """Fill gaps in ``base`` from a second sighting of the same post (e.g. the
    hashtag grid item, then the full post-page item)."""
    for k, v in extra.items():
        if k == "comments":
            base["comments"] = merge_comments(base.get("comments") or [], v or [])
        elif k == "owner":
            owner = base.setdefault("owner", {})
            for ok, ov in (v or {}).items():
                if owner.get(ok) in (None, "", False) and ov not in (None, ""):
                    owner[ok] = ov
        elif isinstance(v, list):
            if v and not base.get(k):
                base[k] = v
        elif base.get(k) in (None, "", False) and v not in (None, ""):
            base[k] = v
    return base


# ── comments ────────────────────────────────────────────────────────────────

def parse_comment(c: dict) -> dict:
    u = c.get("user") or c.get("owner") or {}
    created = c.get("created_at") or c.get("created_at_utc")
    likes = c.get("comment_like_count")
    if likes is None:
        likes = _edge_count(c, "edge_liked_by")
    return {
        "comment_id": str(c.get("pk") or c.get("id") or "") or None,
        "text": clean_text(c.get("text")),
        "username": u.get("username"),
        "user_is_verified": bool(u.get("is_verified")),
        "created_at": iso_from_unix(created),
        "like_count": _int(likes),
        "reply_count": _first(_int(c.get("child_comment_count")), _edge_count(c, "edge_threaded_comments")),
        "parent_comment_id": str(c.get("parent_comment_id")) if c.get("parent_comment_id") else None,
    }


def limit_comments(comments: list[dict], limit: int) -> list[dict]:
    """The first ``limit`` top-level comments, each with all of its replies
    (max_comments_per_post counts comments, not replies)."""
    top = [c for c in comments if not c.get("parent_comment_id")][:limit]
    kept_ids = {id(c) for c in top}
    top_ids = {c.get("comment_id") for c in top}
    out: list[dict] = []
    for c in comments:
        parent = c.get("parent_comment_id")
        if (id(c) in kept_ids) if not parent else (parent in top_ids):
            out.append(c)
    return out


def comment_key(c: dict) -> str:
    """Identity of a comment: its id, else author + time + text, so two equal
    texts from one user at different times stay two comments (M2)."""
    return c.get("comment_id") or f"{c.get('username')}|{c.get('created_at')}|{c.get('text')}"


def merge_comments(existing: list[dict], new: list[dict]) -> list[dict]:
    seen = {comment_key(c) for c in existing}
    out = list(existing)
    for c in new:
        key = comment_key(c)
        if key not in seen and c.get("text"):
            seen.add(key)
            out.append(c)
    return out


# ── profiles ────────────────────────────────────────────────────────────────

def parse_profile(u: dict) -> dict:
    links = [b.get("url") for b in u.get("bio_links") or [] if isinstance(b, dict) and b.get("url")]
    if u.get("external_url"):
        links.insert(0, u["external_url"])
    return {
        "user_id": str(u.get("pk") or u.get("id") or "") or None,
        "username": u.get("username"),
        "full_name": clean_text(u.get("full_name")),
        "biography": clean_text(u.get("biography")),
        "follower_count": _first(_int(u.get("follower_count")), _edge_count(u, "edge_followed_by")),
        "following_count": _first(_int(u.get("following_count")), _edge_count(u, "edge_follow")),
        "media_count": _first(_int(u.get("media_count")), _edge_count(u, "edge_owner_to_timeline_media")),
        "is_verified": bool(u.get("is_verified")),
        "is_business": bool(u.get("is_business_account") or u.get("is_business")),
        "category": u.get("category_name") or u.get("business_category_name") or u.get("category"),
        "external_urls": list(dict.fromkeys(links)),
    }


# ── caption text analysis ───────────────────────────────────────────────────

# Up to whitespace/punctuation, so tags with combining marks ("#i̇phone17")
# or other scripts are kept whole; Latin accents are folded afterwards.
_HASHTAG_RE = re.compile(r"#([^\s#@.,!?;:()\[\]{}\"'…|/\<>]+)", re.UNICODE)
_MENTION_RE = re.compile(r"(?<![\w.])@([A-Za-z0-9._]{1,30})")
_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"')]+", re.I)


def _fold_tag(tag: str) -> str:
    """Lowercase; drop combining marks when the tag is otherwise Latin
    ('i̇phone17' -> 'iphone17', 'viralreeĺs' -> 'viralreels'), leave other
    scripts (Devanagari etc.) untouched."""
    t = unicodedata.normalize("NFKD", tag.lower())
    stripped = "".join(ch for ch in t if not unicodedata.combining(ch))
    return stripped if stripped.isascii() else unicodedata.normalize("NFKC", tag.lower())


def extract_hashtags(text: str | None) -> list[str]:
    tags = (_fold_tag(h) for h in _HASHTAG_RE.findall(text or ""))
    return list(dict.fromkeys(t for t in tags if t and not t.isdigit()))


def extract_mentions(text: str | None) -> list[str]:
    return list(dict.fromkeys(m.rstrip(".").lower() for m in _MENTION_RE.findall(text or "")))


def extract_urls(text: str | None) -> list[str]:
    return list(dict.fromkeys(u.rstrip(".,!") for u in _URL_RE.findall(text or "")))


_CURRENCY = {"₹": "INR", "rs": "INR", "rs.": "INR", "inr": "INR", "$": "USD", "usd": "USD",
             "€": "EUR", "eur": "EUR", "£": "GBP", "gbp": "GBP"}
_PRICE_RE = re.compile(r"(₹|rs\.?|inr|\$|usd|€|eur|£|gbp)\s?(\d{1,3}(?:,\d{2,3})+|\d+)(?:\.(\d{1,2}))?", re.I)


def extract_price(text: str | None) -> dict | None:
    """First price written in the caption, e.g. 'Rs. 79,900' -> {79900.0, INR}."""
    m = _PRICE_RE.search(text or "")
    if not m:
        return None
    amount = float(m.group(2).replace(",", "") + (f".{m.group(3)}" if m.group(3) else ""))
    if amount <= 0:
        return None
    return {"amount": amount, "currency": _CURRENCY.get(m.group(1).lower())}


_SPEC_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("processor", re.compile(
        r"\b(snapdragon\s?\d*\s?(?:gen\s?\d)?(?:\s?(?:elite|\+))?|dimensity\s?\d{3,4}\w*|"
        r"apple\s?a\d{2}(?:\s?(?:bionic|pro))?|a\d{2}\s?(?:bionic|pro)|exynos\s?\d{3,4}|tensor\s?g\d|"
        r"helio\s?\w\d+|intel\s?core\s?(?:ultra\s?)?\w?\d[\w-]*|core\s?i[3579][\w-]*|"
        r"ryzen\s?\d\s?\w*|apple\s?m\d(?:\s?(?:pro|max|ultra))?|\bm[1-5]\s?(?:pro|max|ultra)?\s?chip)", re.I)),
    ("gpu", re.compile(r"\b((?:rtx|gtx)\s?\d{3,4}\w*(?:\s?ti)?|radeon\s?\w+\s?\d*\w*|adreno\s?\d+|mali-?\w+)", re.I)),
    ("battery", re.compile(r"\b(\d{3,5})\s?mah\b", re.I)),
    ("charging", re.compile(r"\b(\d{2,3})\s?w\b(?=[^.\n]{0,20}(?:charg|fast|super|wired|wireless))", re.I)),
    ("refresh_rate", re.compile(r"\b(\d{2,3})\s?hz\b", re.I)),
    ("display_size", re.compile(r"(\d{1,3}(?:\.\d{1,2})?)\s?(?:\"|”|''|-?\s?inch(?:es)?\b|in\b)", re.I)),
    ("resolution", re.compile(r"\b(8k|4k|uhd|qhd\+?|fhd\+?|full\s?hd\+?|2k|1080p|1440p|2160p)\b", re.I)),
    ("panel", re.compile(r"\b(neo\s?qled|qd-?oled|qled|super\s?amoled|amoled|oled|mini[\s-]?led|"
                         r"ltpo|ips|retina|promotion|dynamic\s?amoled)\b", re.I)),
    ("os", re.compile(r"\b(android\s?\d{1,2}|ios\s?\d{1,2}|windows\s?1[01]|macos\s?\w*|one\s?ui\s?[\d.]*|"
                      r"hyperos|oxygenos|funtouch\s?os|coloros|tizen|webos|google\s?tv|android\s?tv)\b", re.I)),
    ("connectivity", re.compile(r"\b(5g|wi-?fi\s?[67]e?|bluetooth\s?[\d.]+)\b", re.I)),
]
_RAM_STORAGE_RE = re.compile(r"\b(\d{1,2})\s?(?:gb)?\s?[+/]\s?(\d{2,4})\s?(gb|tb)\b", re.I)
_RAM_RE = re.compile(r"\b(\d{1,2})\s?gb\s?(?:of\s)?(?:lpddr\w*\s?)?ram\b", re.I)
_STORAGE_RE = re.compile(r"\b(\d{2,4})\s?(gb|tb)\b(?!\s?(?:of\s)?(?:lpddr\w*\s?)?ram)", re.I)
_CAMERA_RE = re.compile(r"\b(\d{1,3})\s?mp\b", re.I)


def extract_specs(text: str | None) -> dict[str, Any]:
    """Specifications stated in free caption text. Only what is written is
    returned; nothing is inferred."""
    t = text or ""
    specs: dict[str, Any] = {}
    m = _RAM_STORAGE_RE.search(t)
    if m:
        specs["ram"] = f"{m.group(1)} GB"
        specs["storage"] = f"{m.group(2)} {m.group(3).upper()}"
    else:
        if (r := _RAM_RE.search(t)):
            specs["ram"] = f"{r.group(1)} GB"
        if (s := _STORAGE_RE.search(t)):
            specs["storage"] = f"{s.group(1)} {s.group(2).upper()}"
    cams = [int(c) for c in _CAMERA_RE.findall(t)]
    if cams:
        specs["camera_mp"] = sorted(set(cams), reverse=True)
    for name, pat in _SPEC_PATTERNS:
        found = pat.search(t)
        if not found:
            continue
        value = clean_text(found.group(1))
        if name == "battery":
            value = f"{value} mAh"
        elif name == "charging":
            value = f"{value} W"
        elif name == "refresh_rate":
            value = f"{value} Hz"
        elif name == "display_size":
            try:
                size = float(value)
            except ValueError:
                continue
            if not 1.0 <= size <= 120:
                continue
            value = f"{value} inch"
        specs[name] = value
    return specs


# ── electronics relevance / categories ──────────────────────────────────────

CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "smartphones": ("smartphone", "smartphones", "phone", "phones", "mobile", "mobiles", "iphone", "android",
                    "galaxy", "pixel", "oneplus", "redmi", "xiaomi", "vivo", "oppo", "realme", "iqoo",
                    "motorola", "nothingphone", "5gphone"),
    "tv": ("tv", "tvs", "television", "televisions", "smarttv", "oled", "qled", "androidtv", "googletv",
           "hometheater", "hometheatre"),
    "laptops": ("laptop", "laptops", "notebook", "macbook", "ultrabook", "chromebook", "gaminglaptop",
                "thinkpad", "zenbook", "vivobook", "ideapad", "pavilion", "inspiron", "xps"),
    "tablets": ("tablet", "tablets", "ipad", "galaxytab", "tab"),
    "wearables": ("smartwatch", "smartwatches", "applewatch", "galaxywatch", "fitnessband", "wearable",
                  "wearables", "smartband"),
    "audio": ("earbuds", "earphones", "headphones", "headset", "airpods", "tws", "speaker", "speakers",
              "soundbar", "neckband"),
    "cameras": ("camera", "cameras", "dslr", "mirrorless", "gopro", "actioncam"),
    "gaming": ("ps5", "playstation", "xbox", "nintendo", "gamingconsole", "console"),
}

_GENERIC = {"the", "a", "an", "for", "with", "and", "or", "of", "in", "on", "new", "best", "latest",
            "buy", "online", "india", "official", "original"}


def _words(text: str | None) -> set[str]:
    # Apostrophes join their word ("men's" -> "mens") instead of splitting it.
    return set(re.findall(r"[a-z0-9]+", re.sub(r"['\u2019]", "", (text or "").lower())))


def _compact(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", re.sub(r"['\u2019]", "", (text or "").lower()))


def _category_of_words(words: set[str]) -> str | None:
    for cat, kws in CATEGORY_KEYWORDS.items():
        if words & set(kws):
            return cat
    return None


def infer_category(text: str | None, search=None) -> str | None:
    """Electronics category from the request first, then the caption."""
    if search is not None:
        cat = _category_of_words(_words(f"{search.product} {' '.join(search.keywords or [])}"))
        if cat:
            return cat
    words = _words(text) | {h.lower() for h in extract_hashtags(text)}
    return _category_of_words(words)


def _required_tokens(search) -> set[str]:
    brand = _words(getattr(search, "brand", None))
    tokens = {t for t in _words(search.product) - brand if t not in _GENERIC and len(t) > 1}
    return tokens or {t for t in brand if len(t) > 1}


def _stem(t: str) -> str:
    return t[:-1] if len(t) > 3 and t.endswith("s") else t


_ALTERNATIVES_RE = re.compile(r"\s*(?:,|&|/|\band\b|\bor\b)\s*", re.I)


def mentions_requested(text: str | None, search) -> bool:
    """True when the caption (incl. hashtags) is about what was requested.

    * A product naming several things ("furniture and home decor",
      "sofas, beds") matches a caption about ANY of them.
    * A category search ("smartphones", "laptops", "smart tv") matches any
      caption naming that category or a well-known product line of it.
    * A specific product ("iPhone 16", "Galaxy S25 Ultra") needs every model
      token as a word, or the tokens run together as in a hashtag (#iphone16)."""
    # Tagged with a hashtag that was searched for: about it by the author's own label.
    tags = set(extract_hashtags(text))
    if tags & set(derive_hashtags(search, limit=50)):
        return True
    parts = [p for p in _ALTERNATIVES_RE.split(search.product or "") if p.strip()]
    if len(parts) > 1:
        return any(_mentions_one(text, _with_product(search, p)) for p in parts)
    return _mentions_one(text, search)


def _with_product(search, product: str):
    from types import SimpleNamespace
    return SimpleNamespace(product=product, brand=getattr(search, "brand", None),
                           keywords=getattr(search, "keywords", None))


def _mentions_one(text: str | None, search) -> bool:
    required = _required_tokens(search)
    if not required:
        return True
    words = _words(text)
    stems = {_stem(w) for w in words}
    category_words = {w for kws in CATEGORY_KEYWORDS.values() for w in kws}
    if required <= category_words | {"smart"}:
        cat = _category_of_words(required)
        kws = set(CATEGORY_KEYWORDS.get(cat or "", ()))
        compact = _compact(text)
        return bool(words & kws) or any(k in compact for k in kws if len(k) > 4)
    if all(t in words or _stem(t) in stems for t in required):
        return True
    ordered = [t for t in re.findall(r"[a-z0-9]+", _compact_spaces(search.product)) if t in required]
    if ordered and "".join(ordered) in _compact(text):
        return True
    # A broad category ("men's clothing", "skin care", "home decor"): no model
    # number and no brand to pin it down, so a caption about ANY of its main
    # words counts, also inside hashtags (#menswear, #skincareroutine).
    if not getattr(search, "brand", None) and not any(any(ch.isdigit() for ch in t) for t in required):
        # Everyday words ("home", "care") say nothing on their own.
        strong = [t for t in required if t not in _WEAK_ALONE] or list(required)
        if any(t in words or _stem(t) in stems for t in strong):
            return True
        tag_text = " ".join(extract_hashtags(text))
        return any(len(t) >= 4 and (t in tag_text or _stem(t) in tag_text) for t in strong)
    return False


# Words too common to show what a caption is about when they appear alone.
_WEAK_ALONE = {"home", "house", "care", "life", "style", "day", "love", "good", "time", "world",
               "art", "design", "set", "kit", "accessories", "products", "items", "stuff", "things"}


def _compact_spaces(text: str | None) -> str:
    """Lower-cased text with apostrophes removed but word gaps kept."""
    return re.sub(r"['\u2019]", "", (text or "").lower())


def derive_hashtags(search, extra: list[str] | None = None, limit: int = 6) -> list[str]:
    """Hashtags to scan: explicit ones first, then the product name run
    together (#iphone16), brand+product (#appleiphone16) and the keywords."""
    out: list[str] = list(extra or [])
    product = _compact(search.product)
    brand = _compact(getattr(search, "brand", None))
    if product:
        out.append(product)
    if brand and product and not product.startswith(brand):
        out.append(brand + product)
    for kw in search.keywords or []:
        k = _compact(kw)
        if k and len(k) > 2:
            out.append(k)
    seen: set[str] = set()
    result = []
    for h in out:
        h = _compact(h)
        if h and h not in seen:
            seen.add(h)
            result.append(h)
    return result[:limit]


# ── influencer / sponsorship ────────────────────────────────────────────────

def influencer_tier(followers: int | None) -> str | None:
    if followers is None:
        return None
    if followers >= 1_000_000:
        return "mega"
    if followers >= 100_000:
        return "macro"
    if followers >= 10_000:
        return "micro"
    if followers >= 1_000:
        return "nano"
    return "regular"


_SPONSOR_TAGS = {"ad", "ads", "sponsored", "paidpartnership", "paidpromotion", "collab", "collaboration",
                 "gifted", "partner", "brandpartner", "promo"}


def is_sponsored(post: dict) -> bool:
    if post.get("is_paid_partnership") or post.get("sponsor_usernames"):
        return True
    caption = post.get("caption") or ""
    if set(extract_hashtags(caption)) & _SPONSOR_TAGS:
        return True
    return bool(re.search(r"paid partnership|sponsored by|in partnership with", caption, re.I))


# ── profile page fallback ───────────────────────────────────────────────────

_META_COUNT_RE = re.compile(r"([\d.,]+\s*[KMBkmb]?)\s+(followers?|following|posts?)\b", re.I)


def profile_from_meta(meta: dict, username: str) -> dict | None:
    """Profile counts from the page's meta description / header text, e.g.
    '12.5K Followers, 300 Following, 812 Posts - See Instagram photos...'."""
    counts: dict[str, int] = {}
    for text in (meta.get("description"), meta.get("header_text")):
        for num, label in _META_COUNT_RE.findall(text or ""):
            key = label.lower().rstrip("s") if label.lower() != "following" else "following"
            if key not in counts and (n := parse_count(num)) is not None:
                counts[key] = n
    if not counts:
        return None
    name = None
    m = re.match(r"\s*(.*?)\s*\(@", meta.get("title") or "")
    if m:
        name = clean_text(m.group(1))
    return {
        "username": username, "full_name": name,
        "follower_count": counts.get("follower"), "following_count": counts.get("following"),
        "media_count": counts.get("post"), "is_verified": bool(meta.get("verified")),
        "external_urls": [u for u in meta.get("links") or [] if "instagram.com" not in u],
        "source": "profile_page_meta",
    }


# ── social-text sentiment (emoji + common Hinglish) ─────────────────────────

_POS_EMOJI = set("❤😍🔥👍👌💯🥰😊😁🙌👏💖💕💗💓💞✨😎🤩😘💪🥳⭐🌟💙💚💛💜🤍🫶😻🙏")
_NEG_EMOJI = set("👎😡😠🤬😞😢😭💔🤮😤😒🙄😑😩😫🤢💩")
_POS_WORDS = {"nice", "awesome", "osm", "op", "mast", "badhiya", "badiya", "zabardast", "jabardast", "superb",
              "lovely", "wow", "fire", "lit", "beautiful", "best", "great", "cool", "amazing", "perfect"}
_NEG_WORDS = {"bekar", "bakwas", "faltu", "worst", "fake", "scam", "waste", "ghatiya", "bad", "trash",
              "overpriced", "lag", "lagging", "heating"}


def social_sentiment(text: str | None) -> str | None:
    """Positive/negative/mixed from emoji and common Instagram slang; None when
    there is no such signal (the caller then keeps its own label)."""
    if not text:
        return None
    pos = sum(1 for ch in text if ch in _POS_EMOJI)
    neg = sum(1 for ch in text if ch in _NEG_EMOJI)
    words = set(re.findall(r"[a-z]+", text.lower()))
    pos += len(words & _POS_WORDS)
    neg += len(words & _NEG_WORDS)
    if pos and neg:
        return "mixed" if min(pos, neg) * 2 >= max(pos, neg) else ("positive" if pos > neg else "negative")
    if pos:
        return "positive"
    if neg:
        return "negative"
    return None


# ── caption language ────────────────────────────────────────────────────────

_LANG_NOISE_RE = re.compile(
    r"#\S+|@[\w.]+|(?:https?://|www\.)\S+"           # hashtags, mentions, links
    r"|\b[a-z]*\d[\w./,=-]*"                          # numbers, prices, phone numbers, model codes
    r"|[₹$€£¥]",
    re.I,
)
_MIN_WORDS_FOR_DETECTION = 6
_MIN_CONFIDENCE = 0.90


def _script_share(text: str) -> tuple[float, str | None]:
    """(share of letters that are non-Latin, dominant non-Latin script name)."""
    counts: dict[str, int] = {}
    latin = 0
    for ch in text:
        if not ch.isalpha():
            continue
        if ch.isascii() or "LATIN" in unicodedata.name(ch, ""):
            latin += 1
        else:
            script = unicodedata.name(ch, "OTHER").split(" ")[0]
            counts[script] = counts.get(script, 0) + 1
    other = sum(counts.values())
    total = latin + other
    if not total:
        return 0.0, None
    return other / total, max(counts, key=counts.get) if counts else None


def detect_post_language(text: str | None, hint: str | None = None) -> str | None:
    """Language of a caption/comment. Product codes, prices, phone numbers,
    hashtags and emoji make raw detection guess wildly (a Samsung price list
    came out as 'de', 'sv', 'tl'...), so noise is removed first and a guess is
    only accepted when confident on enough real words; otherwise the request's
    language (default 'en')."""
    fallback = (hint or "en").strip().lower() or "en"
    if not text or not text.strip():
        return None
    clean = _LANG_NOISE_RE.sub(" ", text)
    clean = "".join(ch if ch.isalpha() or ch.isspace() or ch in "'-" else " " for ch in clean)
    words = re.findall(r"[^\W\d_]{2,}", clean)
    if not words:
        return None  # emoji / numbers only: no language to report
    share, _script = _script_share(clean)
    try:
        from langdetect import DetectorFactory, LangDetectException, detect_langs
        DetectorFactory.seed = 0
        if share >= 0.5:  # mostly Devanagari / Tamil / Arabic ...: the script is a strong signal
            best = detect_langs(clean)[0]
            return {"zh-cn": "zh", "zh-tw": "zh"}.get(best.lang, best.lang)
        if len(words) < _MIN_WORDS_FOR_DETECTION:
            return fallback
        best = detect_langs(" ".join(words))[0]
    except LangDetectException:
        return fallback
    if best.lang == fallback or best.prob >= _MIN_CONFIDENCE:
        return {"zh-cn": "zh", "zh-tw": "zh"}.get(best.lang, best.lang)
    return fallback
