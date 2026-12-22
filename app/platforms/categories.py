from __future__ import annotations

RECORD_TYPE_MENTION = "social_mention"
RECORD_TYPE_LISTING = "product_listing"

LISTING_RECORD_TYPES = {RECORD_TYPE_LISTING}

SOCIAL_PLATFORMS = {"youtube", "instagram", "twitter", "facebook", "google_news"}


def is_social_platform(platform: str | None) -> bool:
    return (platform or "").strip().lower() in SOCIAL_PLATFORMS

class MentionKind:
    CUSTOMER_REVIEW = "customer_review"
    SUPPLIER_FEEDBACK = "supplier_feedback"
    SOCIAL_POST = "social_post"
    SOCIAL_COMMENT = "social_comment"
    ACCOUNT_PROFILE = "account_profile"
    YOUTUBE_VIDEO = "youtube_video"
    YOUTUBE_COMMENT = "youtube_comment"
    NEWS_MENTION = "news_mention"

_CLASSIFICATION = {
    MentionKind.CUSTOMER_REVIEW: ("review", "ecommerce_review", "review"),
    MentionKind.SUPPLIER_FEEDBACK: ("supplier_feedback", "supplier_feedback", "feedback"),
    MentionKind.YOUTUBE_VIDEO: ("youtube_video", "social_video", "video"),
    MentionKind.YOUTUBE_COMMENT: ("youtube_comment", "social_comment", "comment"),
    MentionKind.SOCIAL_POST: ("tweet", "social_media", "social_post"),
    MentionKind.SOCIAL_COMMENT: ("comment", "social_media", "social_comment"),
    MentionKind.ACCOUNT_PROFILE: ("account_profile", "social_media", "account_profile"),
    MentionKind.NEWS_MENTION: ("news_mention", "news_media", "news_article"),
}

def classify_mention(kind: str) -> tuple[str, str, str]:
    return _CLASSIFICATION[kind]
