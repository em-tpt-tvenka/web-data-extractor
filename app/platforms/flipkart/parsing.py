from __future__ import annotations

import calendar
import hashlib
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlencode, urlparse

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
REL_RE = re.compile(r"\b(?:(\d+)|an?)\s*(second|minute|hour|day|week|month|year)s?\s+ago", re.I)

SPEC_HEADERS = {
    "general", "dimensions", "warranty", "connectivity", "display", "camera",
    "battery", "processor", "multimedia", "sound", "other",
    "network & connectivity", "memory & storage", "os & processor",
    "performance", "design", "platform", "storage", "ports", "software",
    "sensors", "audio", "video", "product details", "key features",
    "additional features", "composition", "usage details", "safety information",
}
SPEC_NOISE = {
    "specifications", "read more", "read less", "view more", "view less",
    "show more", "show less", "all details", "know more",
}

MFG_LABELS = [
    ("manufactured_by", r"manufactured\s+by|manufacturer(?:\s+(?:name|details|info|address))?|mfd\.?\s+by|mfg\.?\s+by"),
    ("marketed_by", r"marketed\s+by|marketer(?:\s+(?:name|details))?"),
    ("packed_by", r"packed\s+by|packer(?:\s+(?:name|details))?"),
    ("imported_by", r"imported\s+by|importer(?:\s+(?:name|details))?"),
    ("country_of_origin", r"country\s+of\s+origin"),
    ("generic_name", r"generic\s+name"),
    ("net_quantity", r"net\s+quantity"),
    ("manufacturing_date", r"(?:date\s+of\s+)?manufactur(?:e|ing)\s+date|month\s+and\s+year\s+of\s+manufacture"),
    ("customer_care", r"customer\s+care(?:\s+details)?"),
]
MFG_SPEC_KEYS = {
    "manufactured_by": ["Manufacturer", "Manufactured By", "Manufacturer Name", "Manufacturer Details",
                        "Name and Address of the Manufacturer"],
    "marketed_by": ["Marketed By", "Marketer", "Name and Address of the Marketer"],
    "packed_by": ["Packed By", "Packer", "Packer Details", "Name and Address of the Packer"],
    "imported_by": ["Imported By", "Importer", "Importer Details", "Name and Address of the Importer"],
    "country_of_origin": ["Country of Origin"],
    "generic_name": ["Generic Name"],
    "net_quantity": ["Net Quantity"],
    "manufacturing_date": ["Manufacturing Date", "Date of Manufacture"],
    "customer_care": ["Customer Care", "Customer Care Details"],
}


def sha256(s: str) -> str:
    return hashlib.sha256((s or "").encode("utf-8")).hexdigest()


def slug_upper(s: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", (s or "").upper()).strip("_")


def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_number(s):
    if s is None:
        return None
    s = re.sub(r"[^\d.]", "", str(s))
    if not s:
        return None
    return float(s) if "." in s else int(s)


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def get_ids(url: str) -> dict:
    qs = parse_qs(urlparse(url).query)
    m = re.search(r"/p/(itm[0-9a-z]+)", url, re.I)
    return {
        "product_id": (qs.get("pid") or [None])[0],
        "item_id": m.group(1) if m else None,
        "listing_id": (qs.get("lid") or [None])[0],
    }


def section(text: str, start: str, ends=()) -> str:
    m = re.search(start, text, re.I | re.M)
    if not m:
        return ""
    rest = text[m.end():]
    cut = len(rest)
    for e in ends:
        n = re.search(e, rest, re.I | re.M)
        if n:
            cut = min(cut, n.start())
    return rest[:cut].strip()


def group_offers(block: str, start_regex: str, min_segments: int = 1) -> list:
    # Section/button chrome that can trail onto the last real offer line
    # within a block (a repeated section header, a "View EMI offers" toggle).
    skip = {"best value for you", "apply", "know more", "t&c", "",
            "bank offers", "emi offers", "additional benefits",
            "view emi offers", "view non-emi offers", "view all offers", "view more"}
    # A "<total amount> off" badge sits right before the toggle link at the
    # end of the block, in any section, and doesn't match start_regex's shape.
    badge_re = r"^₹[\d,]+\s*off$"
    offers, cur = [], []
    for line in (l.strip() for l in block.splitlines()):
        if line.lower() in skip:
            continue
        if (re.search(start_regex, line, re.I) or re.search(badge_re, line)) and cur:
            offers.append(" | ".join(cur))
            cur = []
        cur.append(line)
    if cur:
        offers.append(" | ".join(cur))
    # The section header can repeat as a trailing total-amount badge after
    # the last real tile; `skip` drops the header/toggle lines but leaves a
    # bogus one-segment offer with no bank/card info. Every real bank/EMI/loan
    # tile carries at least one more segment, so min_segments filters it out
    # without affecting genuine single-segment offers (min_segments=1 default).
    # A "₹0 off" tile is a section heading ("₹0 off | No Cost EMI offers"),
    # never a real offer.
    return [o for o in dict.fromkeys(offers)
            if o and o.count(" | ") + 1 >= min_segments and not re.match(r"₹\s*0\s*off\b", o, re.I)]


def tidy_variant_attributes(attrs: dict) -> dict:
    """Drop the swatch label "Variant" ("128 GB + 6 GB") when RAM and Storage
    are already known separately: it repeats them, and Flipkart shows it on
    only some colours, so variants of the same phone got different keys."""
    if attrs.get("Variant") and attrs.get("RAM") and attrs.get("Storage"):
        return {k: v for k, v in attrs.items() if k != "Variant"}
    return attrs


def weighted_average(breakdown: dict):
    total = sum(breakdown.values())
    if not total:
        return None
    return round(sum(int(k[0]) * v for k, v in breakdown.items()) / total, 2)


def sub_months(d: date, n: int) -> date:
    idx = d.year * 12 + (d.month - 1) - n
    y, m = divmod(idx, 12)
    m += 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def parse_posted(text: str):
    if not text:
        return None, None
    today = date.today()
    m = REL_RE.search(text)
    if m:
        n = int(m.group(1)) if m.group(1) else 1
        unit = m.group(2).lower()
        if unit in ("second", "minute", "hour"):
            d = today
        elif unit == "day":
            d = today - timedelta(days=n)
        elif unit == "week":
            d = today - timedelta(weeks=n)
        elif unit == "month":
            d = sub_months(today, n)
        else:
            d = sub_months(today, 12 * n)
        return clean(m.group(0)), d.isoformat()
    if re.search(r"\byesterday\b", text, re.I):
        return "yesterday", (today - timedelta(days=1)).isoformat()
    if re.search(r"\btoday\b|just now", text, re.I):
        return "today", today.isoformat()
    m = re.search(r"(\d{1,2})\s+([A-Za-z]{3,9})[,\s]+(\d{4})", text)
    if m and m.group(2)[:3].lower() in MONTHS:
        try:
            return clean(m.group(0)), date(int(m.group(3)), MONTHS[m.group(2)[:3].lower()], int(m.group(1))).isoformat()
        except ValueError:
            pass
    m = re.search(r"([A-Za-z]{3,9})[,\s]+(\d{4})", text)
    if m and m.group(1)[:3].lower() in MONTHS:
        return clean(m.group(0)), date(int(m.group(2)), MONTHS[m.group(1)[:3].lower()], 1).isoformat()
    return None, None


def parse_posted_date(text: str):
    _, iso = parse_posted(text)
    if not iso:
        return None
    try:
        return date.fromisoformat(iso)
    except ValueError:
        return None


# Lines where the spec block ends. Footer/navigation phrases must be the WHOLE
# line, so a spec value that merely starts with "Trending..." or "Privacy..."
# does not cut the remaining specs off (F-L5).
SPEC_STOP_PATTERNS = [
    re.compile(r"^similar products\b", re.I),
    re.compile(r"^trending(?:\s+(?:searches|products|now|stores|brands))?$", re.I),
    re.compile(r"^more about\b", re.I),
    re.compile(r"^ratings?\s*(?:&|and)\s*reviews\b", re.I),
    re.compile(r"^customer ratings\b", re.I),
    re.compile(r"^questions?\s*(?:&|and)\s*answers\b", re.I),
    re.compile(r"^safe and secure\b", re.I),
    re.compile(r"^about us$", re.I),
    re.compile(r"^contact us$", re.I),
    re.compile(r"^flipkart internet\b", re.I),
    re.compile(r"^terms of use$", re.I),
    re.compile(r"^privacy(?: policy)?$", re.I),
    re.compile(r"^hang on, loading content\b", re.I),
    re.compile(r"^consumer policy$", re.I),
    re.compile(r"^group companies$", re.I),
    re.compile(r"^help center\b", re.I),
    re.compile(r"^become a seller\b", re.I),
    re.compile(r"^©\s*\d{4}", re.I),
    re.compile(r"^ad\b", re.I),
]

SPEC_GARBAGE_KEYS = {
    "similar products", "trending", "ad", "hang on, loading content",
    "contact us", "about us", "careers", "flipkart stories", "help",
    "payments", "shipping", "faq", "security", "privacy", "sitemap",
    "karnataka, india", "registered office address:", "become a seller",
    "gift cards", "telephone", "mail us:", "cin : u51109ka2012ptc066107",
    "group companies", "consumer policy", "epr compliance", "myntra", "shopsy", "cleartrip"
}

SPEC_ROW_KEYS_NOT_HEADERS = {
    "in the box", "primary camera features", "secondary camera features",
    "other display features", "other details", "smart phone", "smartphone"
}

# Flipkart's legal/manufacturer-info block sits under its own collapsible tab
# (engine._expand_sections clicks "Manufacturer Info"/"Manufacturing, Packaging
# and Import Info" to reveal it). It's a label-only sub-header, never a key
# with its own value, so it must be recognized as a header here too, or it
# gets consumed as the first row's key, shifting every pair after it by one.
SPEC_LEGAL_SUBHEADER_RE = re.compile(
    r"^manufactur(?:er\s+(?:info|details)|ing,?\s*packaging\s*(?:and|&)\s*import\s+info)$", re.I)


def is_spec_header(line: str) -> bool:
    l = line.strip().lower()
    if l in SPEC_ROW_KEYS_NOT_HEADERS:
        return False
    if l in SPEC_HEADERS or SPEC_LEGAL_SUBHEADER_RE.match(l):
        return True
    return bool(re.fullmatch(r"(?:general|display|camera|processor|os & processor|memory & storage|connectivity|call|multimedia|battery & power|audio|video|dimensions|warranty|additional)\s+(?:features|details|specifications)", l))


# Tokens that are spec VALUES, never spec labels; if one lands in a key slot the
# alternation has shifted and the "key" must be rejected.
_SPEC_VALUE_TOKENS = {"yes", "no", "na", "n/a", "none", "true", "false"}


def _is_valid_spec_key(k: str) -> bool:
    if not k or len(k) <= 1 or len(k) > 80:
        return False
    if k.isdigit() or k in {"₹", "•", "a", "t"} or k.lower() in SPEC_GARBAGE_KEYS:
        return False
    if k.strip().lower() in _SPEC_VALUE_TOKENS:
        return False
    # Lone all-caps "code" words (NANO, QWERTY) are values, not labels; short
    # abbreviations that are real keys (GPU, RAM, NFC, OS) are kept by length.
    if " " not in k and k.isalpha() and k.isupper() and len(k) >= 4:
        return False
    return True


def parse_spec_text(block: str) -> dict:
    lines = [clean(l) for l in block.splitlines()]
    lines = [l for l in lines if l and l.lower() not in SPEC_NOISE]

    sections, current, buf = [], "General", []
    for l in lines:
        if any(p.search(l) for p in SPEC_STOP_PATTERNS):
            break
        if is_spec_header(l):
            sections.append((current, buf))
            current, buf = l.title(), []
        else:
            buf.append(l)
    sections.append((current, buf))

    specs = {}
    for name, items in sections:
        rows = {}
        i = 0
        while i < len(items):
            line = items[i]
            if ":" in line and not line.endswith(":"):
                k, _, v = line.partition(":")
                k_clean = k.strip()
                if _is_valid_spec_key(k_clean):
                    rows[k_clean] = v.strip()
                i += 1
            elif not _is_valid_spec_key(line):
                # A value-shaped / unrecognized line is a section break, not a
                # row: skip it so it doesn't consume the next line as a value.
                i += 1
            elif i + 1 < len(items):
                rows[line] = items[i + 1]
                i += 2
            else:
                rows[line] = ""
                i += 1
        if rows:
            specs.setdefault(name, {}).update(rows)
    return specs


_MAX_SPEC_LABEL_LEN = 50


def clean_specs(specs: dict) -> dict:
    """Two real corruption patterns seen in live Flipkart scrapes, both
    handled here rather than in the page.evaluate() JS (one place to fix
    instead of three nearly-identical extraction code paths in scripts.py):

    1. The same section sometimes gets captured twice under a differently-
       cased title (e.g. "OS & Processor Features" vs "Os & Processor
       Features" -- Chromium's innerText reflects CSS text-transform, so two
       DOM copies of the same header can render with different casing).
       Section titles are merged case-insensitively here, keeping the
       first-seen casing and letting the first-seen value win on any key
       collision, instead of shipping two sections (and doubled-up values
       like "Android Android 16") for what is really one.
    2. A genuine spec *label* is always a short category name ("RAM",
       "Operating System", ...) -- never a full sentence. The existing
       scripts.py length guards (``< 80``) were too loose to catch a
       mis-aligned row whose "label" is actually the previous row's long
       value (observed: a 69-character sensor list ending up as a dict key).
       Anything longer than a real label would ever plausibly be is dropped
       instead of shipped as garbled data.
    """
    seen_titles: dict[str, str] = {}  # lowercased title -> first-seen casing
    out: dict[str, dict] = {}
    for title, rows in specs.items():
        canonical = seen_titles.setdefault(title.strip().lower(), title)
        section = out.setdefault(canonical, {})
        for k, v in rows.items():
            if not k or not v or len(k) > _MAX_SPEC_LABEL_LEN:
                continue
            section.setdefault(k, v)
    return out


def flatten_specs(specs: dict) -> dict:
    return {f"{sec} | {k}": v for sec, rows in specs.items() for k, v in rows.items()}


def find_spec(flat: dict, *names):
    for want in names:
        for k, v in flat.items():
            key = k.split(" | ", 1)[-1].strip().lower()
            if key == want.lower() and v:
                return v
    return None


def parse_breakdown(text: str) -> dict:
    found = re.findall(r"^([1-5])\s*★\s*(?:\n\s*)?([\d,]+)\s*$", text, re.M)
    return {f"{s}_star": to_number(c) for s, c in found}


def parse_feedback_percent(head: str):
    pos = re.search(r"(\d{1,3})\s*%\s*positive\s+feedback", head, re.I | re.S)
    neg = re.search(r"(\d{1,3})\s*%\s*negative\s+feedback", head, re.I | re.S)
    return (int(pos.group(1)) if pos else None, int(neg.group(1)) if neg else None)


def parse_review_summary(text: str) -> dict:
    head = text.split("User reviews sorted by")[0]
    m = re.search(r"([\d,]+)\s+ratings?\s+and\s+([\d,]+)\s+reviews?", head, re.I | re.S)
    breakdown = parse_breakdown(head)
    pos, neg = parse_feedback_percent(head)
    return {
        "total_ratings": to_number(m.group(1)) if m else (sum(breakdown.values()) or None),
        "total_reviews": to_number(m.group(2)) if m else None,
        "average_rating": weighted_average(breakdown),
        "rating_breakdown": breakdown,
        "positive_feedback_percent": pos,
        "negative_feedback_percent": neg,
    }


def split_reviewer(lines):
    if not lines:
        return "", "", 0
    last = lines[-1]
    if last.startswith(",") and len(lines) >= 2:
        return clean(lines[-2]), clean(last.lstrip(", ")), 2
    if len(lines) >= 2 and lines[-2].rstrip().endswith(",") and "," not in last:
        return clean(lines[-2].rstrip(", ")), clean(last), 2
    if "," in last:
        n, _, loc = last.partition(",")
        return clean(n), clean(loc), 1
    return clean(last), "", 1


def parse_reviews(text: str) -> list:
    lines = [l.strip() for l in text.splitlines() if l.strip()]

    starts, i = [], 0
    while i < len(lines):
        m = re.match(r"^([1-5](?:\.\d)?)\s*[•·]\s*(.*)$", lines[i])
        if m:
            starts.append((i, float(m.group(1)), m.group(2).strip(), 1))
            i += 1
            continue
        if re.fullmatch(r"[1-5](?:\.\d)?", lines[i]) and i + 1 < len(lines) and lines[i + 1] in ("•", "·"):
            title = lines[i + 2] if i + 2 < len(lines) else ""
            if title.lower().startswith("review for"):
                title, used = "", 2
            else:
                used = 3
            starts.append((i, float(lines[i]), title, used))
            i += used
            continue
        i += 1

    reviews = []
    for n, (idx, rating, title, used) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        block = lines[idx + used:end]

        v_idx = next((k for k, l in enumerate(block)
                      if re.search(r"verified purchase|certified buyer", l, re.I)), None)
        meta_text = ""
        if v_idx is not None:
            meta_text = " ".join(block[v_idx:v_idx + 3])
            cut = v_idx + 1
            for k in (1, 2):
                if v_idx + k < len(block) and (
                        REL_RE.search(block[v_idx + k]) or block[v_idx + k] in ("·", "•")
                        or re.search(r"\b(today|yesterday)\b|[A-Za-z]{3,9}[,\s]+\d{4}", block[v_idx + k], re.I)):
                    cut = v_idx + k + 1
            block = block[:cut]
        else:
            meta_text = " ".join(block[-4:])
        posted_rel, posted_date = parse_posted(meta_text)

        variant_raw, variant, var_idx = None, {}, -1
        for k, l in enumerate(block):
            if l.lower().startswith("review for"):
                variant_raw, var_idx = clean(l.split(":", 1)[-1]), k
                for part in re.split(r"\s*[•·]\s*", variant_raw):
                    kk, _, vv = part.strip().partition(" ")
                    if kk and vv:
                        variant[kk] = vv.strip()
                break

        h_idx = next((k for k, l in enumerate(block) if re.match(r"^Helpful", l, re.I)), None)
        helpful = second = None
        if h_idx is not None:
            hm = re.search(r"(\d[\d,]*)", block[h_idx])
            nums_after = [to_number(l) for l in block[h_idx + 1:h_idx + 4] if re.fullmatch(r"[\d,]+", l)]
            if hm:
                helpful = to_number(hm.group(1))
                second = nums_after[0] if nums_after else None
            else:
                helpful = nums_after[0] if nums_after else None
                second = nums_after[1] if len(nums_after) > 1 else None

        pre_end = h_idx if h_idx is not None else (v_idx if v_idx is not None else len(block))
        pre = block[var_idx + 1:pre_end]
        name, location, used_lines = split_reviewer(pre)
        body_lines = pre[:len(pre) - used_lines] if used_lines else pre
        body = clean(" ".join(l for l in body_lines if l.lower() not in ("more", "read more", "...")))

        reviews.append({
            "reviewer_name": name,
            # Only used to tell same-named reviewers apart (review_key).
            "reviewer_location": location,
            "rating": rating,
            "title": title,
            "review_text": body,
            "verified_purchase": bool(re.search(r"verified purchase|certified buyer", meta_text, re.I)),
            "posted_date": posted_date,
            "posted_relative": posted_rel,
            "helpful_count": helpful,
            # The second number near "Helpful" is the thumbs-down ("Not helpful")
            # count Flipkart shows right next to it.
            "not_helpful_count": second,
            # Raw "Review for: <label> <value> • ..." text (certified-buyer
            # reviews only), parsed by parse_review_variant_text() for
            # review-to-variant matching in mapper.py.
            "variant_text": variant_raw,
        })
    return reviews


def parse_aspect_head(head: str, chips):
    chip_labels = {clean(c.split("\n")[0]).lower() for c in chips}
    rating = None
    for l in (clean(x) for x in head.splitlines()):
        if l.lower() in chip_labels:
            continue
        if re.fullmatch(r"[1-5](?:\.\d)?", l):
            rating = float(l)
            break
    pos, neg = parse_feedback_percent(head)
    return rating, pos, neg


def build_review_url(page_url: str) -> str:
    u = urlparse(page_url)
    qs = parse_qs(u.query)
    path = u.path.replace("/p/", "/product-reviews/")
    q = {k: qs[k][0] for k in ("pid", "lid") if k in qs}
    q["marketplace"] = qs.get("marketplace", ["FLIPKART"])[0]
    return f"{u.scheme}://{u.netloc}{path}?{urlencode(q)}"


# Each Flipkart review listing (one sort order) stops after 10 pages of 10
# reviews (verified live: page 11+ is empty even when thousands are reported);
# the four sort orders are separate listings, each with its own 100-review
# window. Star, aspect (aid) and certifiedBuyer URL filters did not partition
# the reviews (ignored / identical / empty when loaded by URL).
LISTING_CAP = 100
REVIEW_SORT_ORDERS = {
    "helpful": "MOST_HELPFUL",
    "recent": "MOST_RECENT",
    "positive": "POSITIVE_FIRST",
    "negative": "NEGATIVE_FIRST",
}


def review_listing_url(review_url: str, sort: str) -> str:
    """Review listing for one sort order (``review_url`` from build_review_url)."""
    u = urlparse(review_url)
    qs = {k: v[0] for k, v in parse_qs(u.query).items() if k not in ("page", "sortOrder", "aid", "certifiedBuyer")}
    qs.update({"aid": "overall", "certifiedBuyer": "false", "sortOrder": REVIEW_SORT_ORDERS[sort]})
    return f"{u.scheme}://{u.netloc}{u.path}?{urlencode(qs)}"


def is_login_redirect(url: str | None) -> bool:
    """Flipkart intermittently redirects review pages to /login; a retry loads them."""
    return "/login" in urlparse(url or "").path


def review_key(r: dict) -> tuple:
    """Identity of a parsed review across pages and sort orders. Flipkart
    shows no review id, so this combines everything the review card shows
    that does not change between sort orders (F-C1): besides name, rating,
    title, opening text, date and helpful count, also the reviewer's place
    ("Certified Buyer, Chennai"), the not-helpful count and the variant the
    review is for - so two short, generic reviews ("Good product", ★5) from
    two "Flipkart Customer"s are no longer merged into one. The text stays an
    80-character prefix on purpose: a longer review can be served truncated
    on one page and expanded on another, and must still match itself."""
    return (r.get("reviewer_name"), r.get("reviewer_location"), r.get("rating"), r.get("title"),
            (r.get("review_text") or "")[:80], r.get("posted_relative"), r.get("helpful_count"),
            r.get("not_helpful_count"), r.get("variant_text"))


def review_coverage(available, extracted, listings: list[dict], blocked: bool = False) -> dict:
    """Reported review count vs. reviews extracted (same keys as Amazon /
    Alibaba). ``complete`` is None when Flipkart shows no review count."""
    out = {"reviews_available": available, "reviews_extracted": extracted,
           "coverage_percent": round(min(extracted, available) / available * 100, 1)
           if available and extracted is not None else None,
           "complete": None, "incomplete_reason": None}
    if available is None or extracted is None:
        return out
    out["complete"] = extracted >= available
    if out["complete"]:
        return out
    failed = [l for l in listings if l.get("failed")]
    # A listing that stopped because it reached the requested date window (not
    # a cap, block, or failure) deliberately did not collect Flipkart's
    # all-time review count; that is expected, not an incomplete collection.
    date_scoped = any(str(l.get("stop") or "").startswith("reached date window") for l in listings)
    if blocked:
        reason = "Flipkart blocked the review pages (captcha / access denied)"
    elif failed:
        reason = (f"{len(failed)} review listing(s) could not be loaded (Flipkart kept redirecting "
                  "to login); see review_summary.listings")
    elif date_scoped:
        out["complete"] = True
        return out
    else:
        reason = (f"Flipkart lists at most {LISTING_CAP} reviews per sort order; all "
                  f"{len(listings)} sort orders were loaded to their last page")
    out["incomplete_reason"] = reason
    return out


def with_page(url: str, p: int) -> str:
    u = urlparse(url)
    qs = {k: v[0] for k, v in parse_qs(u.query).items()}
    qs["page"] = str(p)
    return f"{u.scheme}://{u.netloc}{u.path}?{urlencode(qs)}"


def price_from_text(text: str) -> dict:
    out = {"selling": None, "mrp": None, "discount": None}
    head = text[:8000]
    m = re.search(r"(?:↓\s*(\d{1,2})\s*%)|(?:\b(\d{1,2})\s*%\s*off\b)", head, re.I)
    if not m:
        return out
    out["discount"] = f"{m.group(1) or m.group(2)}%"
    start = max(0, m.start() - 160)
    window = head[start: m.end() + 160]
    marker = m.start() - start  # where the discount marker sits in the window
    # Blank "₹500 off" amounts out (same length, so positions stay valid).
    window = re.sub(r"(?:Extra\s*)?₹\s*[\d,]+\s*off", lambda x: " " * len(x.group(0)), window, flags=re.I)
    found = [(to_number(x.group(1)), x.start()) for x in re.finditer(r"₹\s*([\d,]{3,})", window)]
    found = [(n, pos) for n, pos in found if n]
    nums = sorted({n for n, _ in found})
    if len(nums) >= 2:
        mrp = nums[-1]
        # Ignore add-ons/EMI fees that are tiny fractions (< 25%) of the MRP;
        # of the rest, the price printed closest to the discount marker is the
        # selling price it belongs to (F-M6), not simply the first one.
        candidates = [(n, pos) for n, pos in found if mrp * 0.25 <= n < mrp]
        selling = (min(candidates, key=lambda c: abs(c[1] - marker))[0] if candidates else nums[0])
        out["mrp"], out["selling"] = mrp, selling
    return out


def _is_invalid_mfg_val(val: str | None) -> bool:
    if not val:
        return True
    v = str(val).strip().lower()
    if len(v) < 3 or v in SPEC_NOISE:
        return True
    if any(s in v for s in ("show more", "read more", "view all", "view more", "all details",
                            "know more", "details", "manufacturer info", "description",
                            "features", "dimensions", "display", "camera", "battery", "general")):
        return True
    return False


def extract_manufacturer(text: str, flat: dict, brand: str | None = None) -> dict | None:
    out = {}
    for k, names in MFG_SPEC_KEYS.items():
        v = find_spec(flat, *names)
        if v and not _is_invalid_mfg_val(v):
            out[k] = clean(v)

    if not out:
        lines = [clean(l) for l in text.splitlines() if l.strip()]
        label_only = re.compile(r"^(?:" + "|".join(rx for _, rx in MFG_LABELS) + r")\s*:?\s*$", re.I)
        for i, l in enumerate(lines):
            for key, rx in MFG_LABELS:
                if key in out:
                    continue
                m = re.fullmatch(r"(?:" + rx + r")\s*[:\-]\s*(.+)", l, re.I)
                if m:
                    val = m.group(1).strip()
                    if not _is_invalid_mfg_val(val):
                        out[key] = val
                        break
                if re.fullmatch(r"(?:" + rx + r")\s*:?", l, re.I) and i + 1 < len(lines):
                    val = lines[i + 1]
                    if not label_only.match(val) and not _is_invalid_mfg_val(val):
                        out[key] = val
                        break

    for k in list(out.keys()):
        if _is_invalid_mfg_val(out[k]):
            out.pop(k, None)

    if not out:
        if brand:
            return {"name": brand, "manufactured_by": brand}
        return None

    name = out.get("manufactured_by") or out.get("marketed_by")
    if _is_invalid_mfg_val(name):
        name = None
    if not name:
        name = brand
    if name:
        out["name"] = name.split(",")[0].strip()
    if _is_invalid_mfg_val(out.get("manufactured_by")):
        if brand:
            out["manufactured_by"] = brand
        else:
            out.pop("manufactured_by", None)
    return out


def parse_capacity(s):
    if not s:
        return None
    m = re.search(r"([\d.]+)\s*([A-Za-z]+)", str(s))
    if not m:
        return None
    unit = m.group(2).lower()
    unit = {
        "l": "litre", "ltr": "litre", "litres": "litre", "liter": "litre", "liters": "litre",
        "litre": "litre", "gb": "GB", "tb": "TB", "mb": "MB",
        "ml": "ml", "g": "g", "gm": "g", "grams": "g", "gram": "g",
        "kg": "kg", "kgs": "kg", "oz": "oz",
    }.get(unit, unit)
    return {"value": to_number(m.group(1)), "unit": unit}


def parse_energy_rating(s):
    if not s:
        return None
    m = re.search(r"([1-5])\s*[-]?\s*star", str(s), re.I)
    if m:
        return f"{m.group(1)}_star"
    return re.sub(r"[^a-z0-9]+", "_", str(s).lower()).strip("_") or None


def parse_warranty(data: dict):
    flat = data.get("specifications_flat", {})
    candidates = [find_spec(flat, "Warranty Summary", "Warranty", "Warranty Period", "Domestic Warranty")]
    candidates += data.get("warranty_and_policies", {}).get("warranty", [])
    for text in filter(None, candidates):
        m = re.search(r"(\d+)\s*(year|yr|month)", text, re.I)
        if m:
            n = int(m.group(1))
            months = n * 12 if m.group(2).lower().startswith("y") else n
            wtype = "manufacturer" if re.search(r"manufacturer|brand", text, re.I) else None
            return months, wtype
    return None, None


def availability_status(raw):
    r = (raw or "").lower()
    if "instock" in r:
        return "in_stock"
    if "outofstock" in r or "soldout" in r:
        return "out_of_stock"
    if "preorder" in r:
        return "pre_order"
    return None


_IMG_HOST_RE = re.compile(r"^https?://[^/]+", re.I)


def dedupe_images(urls):
    """De-dupe product gallery images by identity, not by exact string match.

    Flipkart serves the SAME image asset from multiple interchangeable CDN
    mirror subdomains (e.g. ``rukminim1``/``rukminim2``/``rukmini1``...) with
    an otherwise identical path, and at several size variants
    (``/image/128/128/...`` vs ``/image/832/832/...``). The dedup key strips
    the scheme+host and normalizes the size segment, so these count as the
    same image; a query string (cache-busting params) is also ignored. The
    first occurrence's URL (normalized to the largest size, 832x832, for best
    resolution) is kept, preserving the original gallery order."""
    seen, out = set(), []
    for u in urls:
        if not u:
            continue
        clean = re.sub(r"/image/\d+/\d+/", "/image/832/832/", u.split("?")[0])
        key = _IMG_HOST_RE.sub("", clean)
        if key not in seen:
            seen.add(key)
            out.append(clean)
    return out


# ── per-review media (images / videos) ───────────────────────────────────────
# Review photos use the rukminim "blobio/.../imr/blobio-imr_<id>" CDN pattern
# (distinct from the product gallery's "/image/.../" pattern), served at
# several sizes; normalised to 832x832 and de-duplicated by blobio-imr id.
_IMR_RE = re.compile(r"blobio|/imr/", re.I)
_IMR_ID_RE = re.compile(r"blobio-imr_[0-9a-fA-F]+\.[A-Za-z0-9]+", re.I)


def is_review_media_url(url: str | None) -> bool:
    """True for a review-photo (blobio-imr) URL, False for gallery images."""
    return bool(url and _IMR_RE.search(url))


def best_review_image(url: str) -> str:
    """Normalise a review-photo URL to the largest size, query stripped."""
    base = url.split("?")[0]
    return re.sub(r"/blobio/\d+/\d+/", "/blobio/832/832/", base)


def dedupe_review_images(urls) -> list:
    """De-duplicate review photos by their blobio-imr id, keeping best-res URLs.
    Non review-media (e.g. gallery) URLs are dropped."""
    seen, out = set(), []
    for u in urls or []:
        if not is_review_media_url(u):
            continue
        b = best_review_image(u)
        m = _IMR_ID_RE.search(b)
        key = m.group(0).lower() if m else b
        if key in seen:
            continue
        seen.add(key)
        out.append(b)
    return out


def _media_norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def attach_review_media(reviews: list, cards: list) -> tuple:
    """Merge per-review images/videos extracted from the DOM review cards into
    the text-parsed ``reviews`` of the SAME page. A card is matched to a review
    by reviewer name plus the review's title or body text appearing in the
    card's text (both are rendered inside the card). Every candidate review is
    scored by how much of its text the card contains; the best one wins, and
    when two reviews score the same the card is left unassigned rather than
    guessed (F-H3). Each card and each review are matched at most once.
    Returns (images_added, videos_added, matched)."""
    imgs_added = vids_added = matched = 0
    used: set = set()
    for card in cards or []:
        imgs = dedupe_review_images(card.get("images") or [])
        vids = list(dict.fromkeys(v for v in (card.get("videos") or []) if v))
        if not imgs and not vids:
            continue
        cnorm = _media_norm(card.get("text"))
        scored = []
        for idx, r in enumerate(reviews):
            if idx in used:
                continue
            name = _media_norm(r.get("reviewer_name"))
            if not (name and len(name) >= 3 and name in cnorm):
                continue
            body = _media_norm(r.get("review_text"))[:80]
            title = _media_norm(r.get("title"))
            score = 0
            if body and body in cnorm:
                score += len(body)
            if title and len(title) >= 3 and title in cnorm:
                score += len(title)
            if score:
                scored.append((score, idx, r))
        if not scored:
            continue
        scored.sort(key=lambda t: t[0], reverse=True)
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            continue  # two reviews fit equally well: do not guess
        _, idx, r = scored[0]
        used.add(idx)
        matched += 1
        if imgs:
            r["images"] = dedupe_review_images((r.get("images") or []) + imgs)
            imgs_added += len(imgs)
        if vids:
            r["videos"] = list(dict.fromkeys((r.get("videos") or []) + vids))
            vids_added += len(vids)
    return imgs_added, vids_added, matched


# ── independent per-variant scraping: combinations + review variant text ────
#
# Flipkart has no single per-SKU attribute table (unlike Amazon's twister
# JSON), so attributes come from two sources, merged together:
#   1. on-page swatches (JS_VARIANTS / `data["variants"]`): each option links
#      to another product id/URL, but only for the one dimension that swatch
#      belongs to - some dimensions (e.g. colour) aren't swatch-linked at all
#      on some listings, which is a platform limitation, not a bug.
#   2. each variant's own specification table, read directly off that SKU's
#      page once visited - more reliable than inferring from swatch text.

_LABEL_CANON = {
    "color": "Colour", "colour": "Colour",
    "storage": "Storage", "internal storage": "Storage", "rom": "Storage",
    "ram": "RAM",
    "size": "Size",
    "variant": "Variant",
    "pack of": "Pack Of",
    "capacity": "Capacity",
    "model": "Model", "model number": "Model", "model name": "Model",
}

# Swatch option text trails price/discount noise (e.g. "128 GB + 4 GB  ↓22%
# 22,999 ₹17,999"); mapper.py applies the same cleanup to the `variants`
# field's own option labels. Duplicated here (not imported from mapper, which
# imports this module) so extract_variant_combinations() can clean option
# text without a circular import.
_VARIANT_OPTION_CUT = re.compile(r"↓|\d[\d,]*\s*₹|₹\s*\d")


def clean_variant_option(text):
    if not isinstance(text, str) or not text:
        return text
    m = _VARIANT_OPTION_CUT.search(text)
    if m:
        text = text[:m.start()]
    return re.sub(r"\s+", " ", text).strip()


_SPEC_ATTR_NAMES = {
    "Colour": ("Color", "Colour"),
    "RAM": ("RAM",),
    "Storage": ("Internal Storage", "Storage", "ROM"),
    "Model": ("Model Number", "Model Name", "Model"),
    "Size": ("Size",),
    "Capacity": ("Capacity",),
}


def attributes_from_specs(flat: dict) -> dict[str, str]:
    """Real variant-defining attributes (Colour/RAM/Storage/Model/...) read
    directly off a product page's OWN specification table (confirmed live:
    "General | Color" = "Awesome Lavender", "Memory & Storage Features | RAM"
    = "8 GB", "... | Internal Storage" = "256 GB") - the most reliable source
    for a SKU's full attribute set, since it comes straight from that SKU's
    own page rather than being inferred from a swatch label. Canonical label
    names line this up with extract_variant_combinations() and
    parse_review_variant_text() below. Never guessed: a dimension whose spec
    row is absent is simply left out."""
    out: dict[str, str] = {}
    for canon, names in _SPEC_ATTR_NAMES.items():
        v = find_spec(flat, *names)
        if v:
            out[canon] = clean(v)
    return out


def extract_variant_combinations(variants: dict) -> list[dict]:
    """Per-product-id variant combinations from Flipkart's own on-page swatch
    discovery (``variants``: ``{label: [{option, url, product_id}, ...]}``,
    already extracted by the engine's JS_VARIANTS from the page's own
    colour/storage/RAM/... swatches - each swatch links to its own real
    Flipkart product page/pid). Unlike the ``variants`` field kept for
    backward compatibility (one representative option list per dimension,
    with noisy option text), this groups by platform product id so every
    distinct SKU is visited once, carrying whatever attribute(s) its OWN
    swatch(es) actually reveal (see module docstring above for why that may
    be a partial combination - never fabricated, never guessed)."""
    out: list[dict] = []
    if not isinstance(variants, dict) or not variants:
        return out
    by_pid: dict[str, dict] = {}
    for label, opts in variants.items():
        if not isinstance(opts, list):
            continue
        canon_label = _LABEL_CANON.get(str(label).strip().lower(), str(label).strip())
        for o in opts:
            if not isinstance(o, dict):
                continue
            pid = o.get("product_id")
            option = clean_variant_option(o.get("option"))
            url = o.get("url")
            if not pid or not option or not url:
                continue
            entry = by_pid.setdefault(pid, {"platform_variant_id": pid, "product_url": url, "attributes": {}})
            entry["attributes"].setdefault(canon_label, option)
    return [c for c in by_pid.values() if c["attributes"]]


def sibling_combos(links: list[dict] | None, exclude_pid: str | None = None) -> list[dict]:
    """Companion to extract_variant_combinations(): turns JS_SIBLING_LINKS'
    generic same-base-product anchor list (any dimension, discovered without
    needing a recognized text label - see that script's docstring for why
    that matters for colour) into the same combo shape used elsewhere.
    Attributes start empty here - deliberately never guessed from link text -
    and are filled once that SKU's own page is visited and its own
    specification table is read (attributes_from_specs)."""
    out: list[dict] = []
    seen: set[str] = set()
    for l in links or []:
        if not isinstance(l, dict):
            continue
        pid, url = l.get("pid"), l.get("url")
        if not pid or not url or pid == exclude_pid or pid in seen:
            continue
        seen.add(pid)
        out.append({"platform_variant_id": pid, "product_url": url, "attributes": {}})
    return out


# The review "Review for:" line uses the same label vocabulary as the on-page
# swatches (see JS_VARIANTS). Matching against that known vocabulary, rather
# than splitting on the first space, is needed because a real label can be
# more than one word (e.g. "Pack of").
_KNOWN_VARIANT_LABELS = sorted(set(_LABEL_CANON), key=len, reverse=True)
_VARIANT_PART_RE = re.compile(
    r"(?i)^(" + "|".join(re.escape(w) for w in _KNOWN_VARIANT_LABELS) + r")\s+(.+)$"
)
_VARIANT_BULLET_RE = re.compile(r"\s*[•·]\s*")


def parse_review_variant_text(text: str | None) -> dict[str, str]:
    """Flipkart's own per-review "Review for: <label> <value> • <label>
    <value> ..." text (certified-buyer reviews only), confirmed live on a
    Samsung Galaxy A36 5G listing, e.g. "Review for: Color Dark Blue • RAM
    8 GB • Storage 128 GB". Dimensions are bullet-separated (• or ·); each
    part is matched against the known label vocabulary (_KNOWN_VARIANT_LABELS)
    rather than split on the first space, so a real multi-word label is never
    mis-split. Returns {} when the text is empty or no known label is
    recognized in any part - never guessed from free text."""
    if not text:
        return {}
    out: dict[str, str] = {}
    for part in _VARIANT_BULLET_RE.split(text):
        part = part.strip()
        if not part:
            continue
        m = _VARIANT_PART_RE.match(part)
        if not m:
            continue
        label = _LABEL_CANON.get(m.group(1).strip().lower())
        value = clean(m.group(2))
        if label and value:
            out[label] = value
    return out
