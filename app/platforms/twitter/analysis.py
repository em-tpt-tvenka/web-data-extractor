from __future__ import annotations

import re
from collections import Counter

_TOKEN_RE = re.compile(r"[a-z0-9]+", re.I)
_TOKEN_ALIASES = {
    "smartphones": "smartphone",
    "phones": "phone",
    "mobiles": "mobile",
    "tvs": "tv",
    "televisions": "television",
    "laptops": "laptop",
    "tablets": "tablet",
    "cameras": "camera",
    "watches": "watch",
    "batteries": "battery",
    "reviews": "review",
    "products": "product",
    "devices": "device",
    "machines": "machine",
    "washers": "washer",
}
_PRODUCT_PHRASE_ALIASES = {
    "washing machine": ("washer", "laundry machine", "clothes washer"),
}
_GENERIC_PRODUCT_WORDS = {
    "a", "an", "the", "for", "and", "or", "with", "new", "best", "review",
    "reviews", "product", "device", "mobile", "phone", "smartphone", "tv",
    "tvs", "television", "smart", "laptop", "tablet", "camera", "watch",
}
_REVIEW_CONTEXT = {
    "review", "bought", "buy", "purchased", "using", "used", "experience",
    "battery", "camera", "display", "screen", "performance", "price", "issue",
    "problem", "recommend", "worth", "quality", "feature", "launch", "announced",
}
_DEVICE_CONTEXT = {
    "qled", "oled", "uhd", "hdmi", "remote", "panel", "smart", "television",
    "display", "screen", "picture", "resolution", "refresh", "inch", "4k", "8k",
    "battery", "camera", "processor", "chipset", "storage", "ram",
    "smartphone", "phone", "mobile", "tv", "laptop", "tablet", "watch",
}
_ENTERTAINMENT_TERMS = {
    "movie", "film", "trailer", "cinema", "actor", "actress", "episode", "series",
}
_POSITIVE_TERMS = {
    "amazing", "excellent", "fantastic", "good", "great", "love", "perfect",
    "recommend", "smooth", "superb", "wonderful", "impressed", "reliable",
}
_NEGATIVE_TERMS = {
    "bad", "broken", "complaint", "defect", "disappointed", "drains", "faulty",
    "freeze", "heating", "issue", "lag", "poor", "problem", "slow", "stopped",
    "terrible", "worse", "worst",
}
_PURCHASE_TERMS = {
    "bought", "purchase", "purchased", "ordered", "using", "used", "owned",
    "delivery", "arrived",
}
_SPAM_TERMS = {"giveaway", "raffle", "promo-code", "referral"}
_AD_TERMS = {"ad", "advert", "advertisement", "sponsored", "sponsorship"}
_TECH_TERMS = {
    "android", "battery", "camera", "electronics", "gadget", "laptop", "mobile",
    "phone", "processor", "qled", "reviewer", "smartphone", "technology", "tech",
    "television", "tv",
}
_STOP_REVIEW_TERMS = {"review", "reviews", "product", "the", "and", "for", "with"}


def _tokens(text: str | None) -> list[str]:
    return [
        _TOKEN_ALIASES.get(token, token)
        for token in _TOKEN_RE.findall((text or "").casefold())
    ]


def normalize_brand(brand: str | None) -> str | None:
    if brand and brand.strip().casefold() in {"all", "any", "all brands", "any brand"}:
        return None
    return brand


def _contains_phrase(tokens: list[str], phrase: str) -> bool:
    phrase_tokens = _tokens(phrase)
    if not phrase_tokens or len(phrase_tokens) > len(tokens):
        compact_phrase = "".join(phrase_tokens)
        if not compact_phrase:
            return False
        return any(token == compact_phrase for token in tokens)
    width = len(phrase_tokens)
    if any(
        tokens[index:index + width] == phrase_tokens
        for index in range(len(tokens) - width + 1)
    ):
        return True
    compact_phrase = "".join(phrase_tokens)
    min_width = max(1, width - 1)
    max_width = min(len(tokens), width + 1)
    for candidate_width in range(min_width, max_width + 1):
        if any(
            "".join(tokens[index:index + candidate_width]) == compact_phrase
            for index in range(len(tokens) - candidate_width + 1)
        ):
            return True
    return False


def product_relevance(
    text: str,
    *,
    product: str,
    brand: str | None,
    category: str | None,
    keywords: list[str],
    aliases: list[str],
    minimum_score: float,
) -> dict:
    tokens = _tokens(text)
    token_set = set(tokens)
    product_tokens = _tokens(product)
    brand_tokens = _tokens(normalize_brand(brand))
    category_tokens = _tokens(category)
    meaningful_product_tokens = [
        token for token in product_tokens if token not in _GENERIC_PRODUCT_WORDS
    ]
    model_tokens = [token for token in product_tokens if any(char.isdigit() for char in token)]

    product_aliases = _PRODUCT_PHRASE_ALIASES.get(
        " ".join(_tokens(product)), ()
    )
    phrases = list(dict.fromkeys([product, *product_aliases, *aliases, *keywords]))
    matched_phrases = [
        phrase for phrase in phrases if phrase.strip() and _contains_phrase(tokens, phrase)
    ]
    brand_match = bool(brand_tokens) and all(token in token_set for token in brand_tokens)
    product_phrase_match = (
        _contains_phrase(tokens, product)
        or any(_contains_phrase(tokens, alias) for alias in product_aliases)
    )
    model_match = any(token in token_set for token in model_tokens)
    # Synonyms/aliases are the requester's own names for the product (e.g.
    # "iPhone", "Android phone" for "smartphone"), and X is searched with them,
    # so a post containing one is about the product.
    alias_match = any(
        alias.strip() and _contains_phrase(tokens, alias) for alias in aliases
    )
    meaningful_match = bool(meaningful_product_tokens) and all(
        token in token_set for token in meaningful_product_tokens
    )
    category_match = bool(category_tokens) and all(token in token_set for token in category_tokens)
    matched_keywords = [
        phrase for phrase in keywords
        if phrase.strip() and _contains_phrase(tokens, phrase)
        and any(token not in _STOP_REVIEW_TERMS for token in _tokens(phrase))
    ]
    specific_keyword_match = any(
        token not in _GENERIC_PRODUCT_WORDS
        and token not in _REVIEW_CONTEXT
        and token not in _DEVICE_CONTEXT
        for phrase in matched_keywords
        for token in _tokens(phrase)
    )
    contextual_match = bool(token_set & _REVIEW_CONTEXT)

    generic_only_product = not meaningful_product_tokens
    device_context = bool(token_set & _DEVICE_CONTEXT)
    has_specific_product_signal = (
        product_phrase_match and not generic_only_product
    ) or model_match or meaningful_match or alias_match
    entertainment_only = (
        bool(token_set & _ENTERTAINMENT_TERMS)
        and not device_context
        and not has_specific_product_signal
    )

    if entertainment_only:
        score = 0.1
        reason = "entertainment content without product/device context"
    elif product_phrase_match and not generic_only_product:
        score = 0.98
        reason = "exact product name appears in the post"
    elif alias_match:
        score = 0.9
        reason = "configured product synonym appears in the post"
    elif model_match and (brand_match or meaningful_match or category_match):
        score = 0.95
        reason = "product model and identifying context match"
    elif meaningful_match and (brand_match or category_match or contextual_match):
        score = 0.88
        reason = "product identifiers match with relevant context"
    elif generic_only_product and brand_match and device_context:
        score = 0.86
        reason = "brand and product category match with device context"
    elif generic_only_product and brand_match and specific_keyword_match:
        score = 0.88
        reason = "brand and product category match with a specific search term"
    elif generic_only_product and device_context and (
        brand_match or category_match or product_phrase_match
    ):
        score = 0.84
        reason = "product category and device-specific context match"
    elif brand_match and product_phrase_match and contextual_match:
        score = 0.82
        reason = "brand, product category, and product discussion match"
    else:
        score = 0.0
        reason = "no sufficiently specific product match"

    if score and matched_keywords:
        score = min(0.99, score + 0.02)
    return {
        "score": round(score, 2),
        "is_relevant": score >= minimum_score,
        "matched_keywords": matched_keywords,
        "matched_terms": matched_phrases,
        "reason": reason if score >= minimum_score else f"rejected: {reason}",
    }


def sentiment(text: str) -> str:
    words = set(_tokens(text))
    positive = bool(words & _POSITIVE_TERMS)
    negative = bool(words & _NEGATIVE_TERMS)
    if positive and negative:
        return "mixed"
    if positive:
        return "positive"
    if negative:
        return "negative"
    return "neutral"


def review_category(text: str) -> dict:
    words = set(_tokens(text))
    value = sentiment(text)
    customer_experience = bool(words & _PURCHASE_TERMS)
    if words & _SPAM_TERMS:
        category = "spam"
    elif words & _AD_TERMS:
        category = "advertisement"
    elif words & {"launch", "announced", "announces", "unveiled"}:
        category = "product_announcement"
    elif words & {"news", "report", "reports", "breaking"}:
        category = "news"
    elif "?" in text:
        category = "product_question"
    elif words & {"compare", "comparison", "versus", "vs"}:
        category = "product_comparison"
    elif value == "negative":
        category = "product_complaint"
    elif words & {"recommend", "recommended", "recommendation"}:
        category = "product_recommendation"
    elif customer_experience:
        category = "purchase_experience"
    elif value in {"positive", "mixed"}:
        category = "product_opinion"
    else:
        category = "general_discussion"
    return {
        "category": category,
        "sentiment": value,
        "is_customer_review": customer_experience and value != "neutral",
    }


def classify_account(
    *,
    display_name: str | None,
    username: str | None,
    bio: str | None,
    verified: bool | None,
    follower_count: int | None,
    relevant_post_count: int,
    customer_review_count: int,
    influencer_min_followers: int,
    brand: str | None = None,
) -> dict:
    combined = " ".join((display_name or "", username or "", bio or "")).casefold()
    brand_is_official = bool(brand and brand.casefold() in combined and verified)
    if verified and ("official" in combined or brand_is_official):
        account_type = "Brand Official Account"
    elif re.search(r"\b(retailer|retail|shop|store|seller)\b", combined):
        account_type = "Retailer"
    elif re.search(r"\b(news|media|press|journalist)\b", combined):
        account_type = "News Account"
    elif (
        follower_count is not None
        and follower_count > influencer_min_followers
        and bool(set(_tokens(combined)) & _TECH_TERMS)
        and (relevant_post_count >= 2 or customer_review_count >= 1)
    ):
        account_type = "Technology Influencer"
    elif re.search(r"\b(review|reviewer|unboxing)\b", combined):
        account_type = "Product Reviewer"
    elif customer_review_count:
        account_type = "Regular Customer"
    else:
        account_type = "Other"
    return {
        "account_type": account_type,
        "is_influencer": account_type == "Technology Influencer",
    }


def engagement_rate(metrics: dict, follower_count: int | None) -> float | None:
    if not follower_count:
        return None
    values = [
        metrics.get(key) for key in ("likes", "comments", "reposts", "quotes")
        if metrics.get(key) is not None
    ]
    if not values:
        return None
    interactions = sum(int(value) for value in values)
    return round(interactions / follower_count * 100, 4)


def account_post_counts(posts: list[dict]) -> Counter[str]:
    counts: Counter[str] = Counter()
    for post in posts:
        handle = post.get("author_handle")
        if handle:
            counts[handle.casefold()] += 1
    return counts


_KNOWN_ELECTRONICS_BRANDS: tuple[str, ...] = (
    "Samsung", "Apple", "Sony", "LG", "Motorola", "OnePlus", "Xiaomi", "Redmi",
    "Poco", "iQOO", "Vivo", "Oppo", "Realme", "Google", "Nothing", "Asus",
    "Acer", "Dell", "HP", "Lenovo", "MSI", "Toshiba", "TCL", "Hisense",
    "Panasonic", "Philips", "Whirlpool", "Bosch", "Haier", "Voltas", "Daikin",
    "Godrej", "IFB", "Hitachi", "Sharp", "Bose", "JBL", "Sennheiser", "Boat",
    "Noise", "Fire-Boltt", "Garmin", "Canon", "Nikon", "Fujifilm", "GoPro",
    "Microsoft", "Nintendo", "Nvidia", "AMD", "Intel", "Huawei", "Honor",
)

_BRAND_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (brand, re.compile(rf"\b{re.escape(brand)}\b", re.I))
    for brand in _KNOWN_ELECTRONICS_BRANDS
]

_PRICE_PATTERNS: list[tuple[str | None, re.Pattern[str]]] = [
    ("INR", re.compile(r"(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d{1,2})?)(?:\s*(k|lakh|lac))?\b", re.I)),
    ("BRL", re.compile(r"(?<!\w)R\$\s*([\d.,]+)\b", re.I)),
    ("USD", re.compile(r"(?:US\$|\$|USD)\s*([\d,]+(?:\.\d{1,2})?)(?:\s*(k))?\b", re.I)),
    ("EUR", re.compile(r"(?:€|EUR)\s*([\d,]+(?:\.\d{1,2})?)(?:\s*(k))?\b", re.I)),
    ("GBP", re.compile(r"(?:£|GBP)\s*([\d,]+(?:\.\d{1,2})?)(?:\s*(k))?\b", re.I)),
    (
        None,
        re.compile(
            r"\b(?:price|mrp|offer\s*price|deal\s*price|starts?\s*at|starting\s*at|available\s*at)\s*[:\-]?\s*"
            r"([\d,]{3,}(?:\.\d{1,2})?)\b",
            re.I,
        ),
    ),
]


def extract_brand(text: str | None, preferred_brand: str | None = None) -> str | None:
    if not text:
        return None
    if preferred_brand and preferred_brand.strip():
        pb = preferred_brand.strip()
        if re.search(rf"\b{re.escape(pb)}\b", text, re.I):
            return pb
    for brand, pattern in _BRAND_PATTERNS:
        if pattern.search(text):
            return brand
    return None


def extract_price(text: str | None, default_currency: str | None = None) -> dict | None:
    if not text:
        return None
    inferred_currency = default_currency.upper() if default_currency else None
    if not inferred_currency:
        low = text.casefold()
        if "flipkart" in low or "amazon.in" in low or "india" in low:
            inferred_currency = "INR"

    for currency, pattern in _PRICE_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        raw_num = match.group(1)
        if currency == "BRL":
            if "," in raw_num:
                raw_num = raw_num.replace(".", "").replace(",", ".")
            elif raw_num.count(".") > 1 or (
                "." in raw_num and len(raw_num.rsplit(".", 1)[1]) == 3
            ):
                raw_num = raw_num.replace(".", "")
        else:
            raw_num = raw_num.replace(",", "")
        try:
            amount = float(raw_num)
        except ValueError:
            continue
        suffix = (match.group(2) if match.lastindex and match.lastindex >= 2 else None) or ""
        suffix_low = suffix.lower()
        if suffix_low == "k":
            amount *= 1_000
        elif suffix_low in {"lakh", "lac"}:
            amount *= 100_000
        if amount <= 0:
            continue
        return {
            "amount": round(amount, 2),
            "currency": currency or inferred_currency,
            "raw": match.group(0).strip(),
        }
    return None


def extract_product_specs(text: str | None) -> dict[str, str]:
    if not text:
        return {}
    specs: dict[str, str] = {}

    if m := re.search(r"\b(\d{1,2}(?:\.\d{1,2})?)\s*[- ]?(?:inch|inches|\")\b", text, re.I):
        specs["display_size"] = f"{m.group(1)} inch"
    if m := re.search(r"\b(8K|4K|UHD|QHD\+|FHD\+|Full\s*HD|FHD|HD\s*Ready|2K|1080p)\b", text, re.I):
        specs["resolution"] = m.group(1)
    if m := re.search(
        r"\b(QD-OLED|Dynamic\s*AMOLED|Super\s*AMOLED|LTPO\s*AMOLED|AMOLED|QLED|Mini\s*LED|OLED|IPS\s*LCD|LED|LCD)\b",
        text,
        re.I,
    ):
        specs["panel_type"] = m.group(1)
    if m := re.search(r"\b(60|90|120|144|165|240)\s*Hz\b", text, re.I):
        specs["refresh_rate"] = f"{m.group(1)}Hz"
    if m := re.search(r"\b(\d{1,3})\s*GB\s*(?:LPDDR\dX?\s*)?RAM\b", text, re.I):
        specs["ram"] = f"{m.group(1)}GB"
    if m := re.search(
        r"\b(\d{2,4}\s*GB|\d{1,2}\s*TB)\s*(?:SSD|NVMe|UFS\s*[\d.]*|ROM|storage|internal)?\b",
        text,
        re.I,
    ):
        val = re.sub(r"\s+", "", m.group(1)).upper()
        if not ("ram" in specs and val == specs["ram"].upper()):
            specs["storage"] = val
    if m := re.search(
        r"\b(Snapdragon\s+\d+(?:\s+Gen\s+\d+)?(?:\s+Plus|\s+s)?|Dimensity\s+\d+\w*|Exynos\s+\d+|"
        r"Apple\s+M\d(?:\s+(?:Pro|Max|Ultra))?|A\d{2}\s*(?:Pro|Bionic)|"
        r"Intel\s+Core\s+(?:Ultra\s+)?i?[3579](?:-\w+)?|AMD\s+Ryzen\s+[3579](?:\s+\w+)?)\b",
        text,
        re.I,
    ):
        specs["processor"] = re.sub(r"\s+", " ", m.group(1)).strip()
    if m := re.search(r"\b(\d{4,5})\s*mAh\b", text, re.I):
        specs["battery"] = f"{m.group(1)}mAh"
    if m := re.search(r"\b(\d{2,3})\s*W\s*(?:fast\s*charg(?:ing|er)|hypercharge|supervooc|charging)?\b", text, re.I):
        # Distinguish audio wattage ("Sound 40W" / "40W speaker") from charging wattage.
        context_slice = text[max(0, m.start() - 16):min(len(text), m.end() + 16)].lower()
        if any(w in context_slice for w in ("sound", "audio", "speaker", "dolby", "rms")):
            specs["audio"] = f"{m.group(1)}W"
        elif "charg" in context_slice or "adapter" in context_slice or "watt" in context_slice:
            specs["charging"] = f"{m.group(1)}W"
        else:
            specs["power_output"] = f"{m.group(1)}W"
    if "audio" not in specs and (m := re.search(r"\b(Dolby\s+Atmos|Dolby\s+Audio|DTS:X)\b", text, re.I)):
        specs["audio"] = m.group(1)
    if m := re.search(r"\b(\d{2,3})\s*MP\b", text, re.I):
        specs["camera"] = f"{m.group(1)}MP"
    if m := re.search(
        r"\b(Google\s+TV|Android\s+TV|Android\s+\d{2}|iOS\s+\d{2}|Windows\s+11|macOS|webOS|Tizen)\b",
        text,
        re.I,
    ):
        specs["operating_system"] = re.sub(r"\s+", " ", m.group(1)).strip()
    if m := re.search(r"\b(5G|Wi-Fi\s*[67]E?|HDMI\s*2\.1|Bluetooth\s*5\.\d)\b", text, re.I):
        specs["connectivity"] = m.group(1)
    if m := re.search(r"\b(\d+(?:\.\d+)?\s*(?:kg|litre|liter|l\b|ton))\b", text, re.I):
        specs["capacity"] = re.sub(r"\s+", " ", m.group(1)).strip()
    if m := re.search(r"\b(202[4-9]\s+Edition)\b", text, re.I):
        specs["edition"] = m.group(1)
    if m := re.search(r"\b([A-Z]{2,4}[-]?[A-Z0-9]{3,10})\b", text):
        candidate = m.group(1)
        if any(ch.isdigit() for ch in candidate) and any(ch.isalpha() for ch in candidate):
            if not re.fullmatch(r"\d+(?:GB|TB|MP|W|HZ|MAH|K|P)", candidate, re.I):
                specs["model_number"] = candidate

    return specs
