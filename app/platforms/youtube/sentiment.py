"""Deterministic sentiment for YouTube comments and transcripts.

Builds on the review lexicon in ``app.reporting.nlp.lexicon`` (same labels and
the same ``net_sentiment`` formula as the reports) and adds what comment text
needs: emojis, social-media slang and a small Telugu / Hindi word list. Text
with no signal is ``unclassified`` and excluded from the percentages.

    classified    = positive + negative + mixed
    net_sentiment = positive/classified*100 - negative/classified*100
"""

from __future__ import annotations

import re
from typing import Any

from app.reporting.nlp.lexicon import NEGATIVE_WORDS, NEGATORS, POSITIVE_WORDS

METHOD = "lexicon_v1"

_SOCIAL_POSITIVE = frozenset({
    "super", "superb", "wow", "cool", "loving", "lovely", "fab", "fabulous", "brilliant",
    "outstanding", "incredible", "killer", "beast", "solid", "stunning", "gorgeous",
    "helpful", "informative", "useful", "thanks", "thank", "congrats", "congratulations",
    "goat", "fire", "dope", "valuable", "detailed", "liked",
    "nicee", "sooper", "osm", "awsm", "affordable", "improved",
    "keka", "adhirindi", "bagundi", "bagundhi", "bavundi", "baagundi",
})
_SOCIAL_NEGATIVE = frozenset({
    "flop", "trash", "garbage", "rubbish", "boring", "fraud", "cheater", "fake",
    "overrated", "expensive", "costly", "bloatware", "ads", "hang", "hangs", "heats",
    "lagging", "crash", "crashes", "dislike", "disappointment", "sucks", "lame",
    "downgrade", "clickbait", "bakwas",
    "worstt", "dabba", "bagaledu", "baledu", "chetha",
})
_EMOJI_POSITIVE = (
    "😍", "🥰", "😊", "😁", "😀", "😃", "😄", "👍", "👌", "👏", "🙌", "🔥", "💯", "❤", "💖",
    "💕", "💙", "💚", "🤩", "😎", "🥳", "🎉", "✨", "💪", "🙏", "⭐", "🌟",
)
_EMOJI_NEGATIVE = (
    "😡", "😠", "🤬", "👎", "😞", "😔", "😢", "😭", "💩", "🤮", "🤢", "😤", "😒", "🙄", "😩", "😫",
)
# Non-Latin script words matched as substrings (no word boundaries in these scripts).
_SCRIPT_POSITIVE = (
    "బాగుంది", "బాగున్నాయి", "బావుంది", "సూపర్", "అద్భుతం", "చాలా బాగా", "బెస్ట్", "థాంక్స్",
    "अच्छा", "बढ़िया", "बहुत बढ़िया", "शानदार", "मस्त", "सुपर", "बेस्ट", "धन्यवाद",
)
_SCRIPT_NEGATIVE = (
    "బాగాలేదు", "బాలేదు", "వేస్ట్", "చెత్త", "వరస్ట్", "డబ్బా",
    "बेकार", "खराब", "बकवास", "घटिया", "फालतू", "बेकार है",
)

POSITIVE = POSITIVE_WORDS | _SOCIAL_POSITIVE
NEGATIVE = (NEGATIVE_WORDS | _SOCIAL_NEGATIVE) - {"return"}  # "return" is not negative in comments
_TOKEN_RE = re.compile(r"[a-z]+(?:'[a-z]+)?")
_LABELS = ("positive", "negative", "mixed", "neutral", "unclassified")
# Fewer classified comments than this give no overall verdict.
MIN_CLASSIFIED_FOR_OVERALL = 5


def polarity(text: str | None) -> tuple[int, int]:
    """``(positive_hits, negative_hits)`` with simple negation handling."""
    raw = text or ""
    tokens = _TOKEN_RE.findall(raw.lower())
    pos = neg = 0
    for i, tok in enumerate(tokens):
        negated = i > 0 and tokens[i - 1] in NEGATORS
        if tok in POSITIVE:
            pos, neg = (pos, neg + 1) if negated else (pos + 1, neg)
        elif tok in NEGATIVE:
            pos, neg = (pos + 1, neg) if negated else (pos, neg + 1)
    pos += sum(raw.count(e) > 0 for e in _EMOJI_POSITIVE)
    neg += sum(raw.count(e) > 0 for e in _EMOJI_NEGATIVE)
    # Longest phrases first so "బాగాలేదు" (not good) is not also read as positive.
    for w in _SCRIPT_NEGATIVE:
        if w in raw:
            neg += 1
            raw = raw.replace(w, " ")
    pos += sum(1 for w in _SCRIPT_POSITIVE if w in raw)
    return pos, neg


def classify(text: str | None) -> dict[str, Any]:
    """Sentiment of one text: ``label`` plus a score in [-1, 1]."""
    pos, neg = polarity(text)
    if pos == 0 and neg == 0:
        label = "unclassified"
    elif pos and neg and abs(pos - neg) <= 1:
        label = "mixed"
    else:
        label = "positive" if pos > neg else "negative"
    score = round((pos - neg) / (pos + neg), 2) if (pos + neg) else 0.0
    return {"label": label, "score": score, "positive_hits": pos, "negative_hits": neg}


def _pct(n: int, d: int) -> float:
    return round(n / d * 100, 1) if d else 0.0


def summarize(comments: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-comment ``sentiment`` labels for the video."""
    counts = {k: 0 for k in _LABELS}
    w_pos = w_neg = w_all = 0
    for c in comments:
        label = (c.get("sentiment") or {}).get("label") or "unclassified"
        counts[label] = counts.get(label, 0) + 1
        if label in ("positive", "negative", "mixed"):
            weight = 1 + int(c.get("like_count") or 0)  # a liked comment speaks for more viewers
            w_all += weight
            w_pos += weight if label == "positive" else 0
            w_neg += weight if label == "negative" else 0
    classified = counts["positive"] + counts["negative"] + counts["mixed"] + counts["neutral"]
    net = round(_pct(counts["positive"], classified) - _pct(counts["negative"], classified), 1)
    if classified < MIN_CLASSIFIED_FOR_OVERALL:
        overall = "insufficient_data"
    elif net >= 20:
        overall = "positive"
    elif net <= -20:
        overall = "negative"
    else:
        overall = "mixed"
    return {
        "method": METHOD,
        "comments_analyzed": len(comments),
        "classified": classified,
        **counts,
        "positive_pct": _pct(counts["positive"], classified),
        "negative_pct": _pct(counts["negative"], classified),
        "mixed_pct": _pct(counts["mixed"], classified),
        "coverage_pct": _pct(classified, len(comments)),
        "net_sentiment": net,
        "like_weighted_net_sentiment": round(_pct(w_pos, w_all) - _pct(w_neg, w_all), 1),
        "overall": overall,
    }
