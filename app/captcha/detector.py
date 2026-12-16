from __future__ import annotations

from app.captcha.models import ChallengeSubType
from app.platforms import access_challenge
from app.platforms.access_challenge import AccessStatus, DetectionResult

# Substring markers for sub-classifying *within* AccessStatus.CAPTCHA. These
# never widen or loosen what counts as blocked -- access_challenge.classify_*
# remains the sole source of truth for that; this only labels CAPTCHAs that
# are already-detected more precisely.
_RECAPTCHA_MARKERS = ("recaptcha", "www.google.com/recaptcha", "grecaptcha")
_HCAPTCHA_MARKERS = ("hcaptcha.com", "h-captcha")
_TURNSTILE_MARKERS = ("challenges.cloudflare.com/turnstile", "cf-turnstile")


class CaptchaDetector:
    """Detects and sub-classifies access challenges. Reuses
    ``access_challenge.classify_response``/``classify_text`` as the ground
    truth for *whether* something is blocked and *which* bucket
    (CAPTCHA/ACCESS_DENIED/RATE_LIMITED) it falls into -- this class never
    reimplements or loosens that split, and in particular never treats every
    HTTP 403/429 as a CAPTCHA (that distinction already lives in
    ``classify_response``)."""

    def detect(
        self,
        *,
        text: str | None = None,
        status: int | None = None,
        url: str = "",
        extra_captcha: tuple[str, ...] = (),
        extra_captcha_url: tuple[str, ...] = (),
        extra_rate_limit: tuple[str, ...] = (),
        extra_access_denied: tuple[str, ...] = (),
        checkpoint_kind: str | None = None,
    ) -> tuple[DetectionResult, str]:
        """Returns ``(detection, sub_type)``. ``checkpoint_kind`` lets a
        platform's own URL-based classifier (e.g. Instagram's
        ``checkpoint_kind()``) feed a result in directly instead of this
        detector reimplementing platform-specific URL parsing."""
        if checkpoint_kind:
            return (
                DetectionResult(AccessStatus.CAPTCHA, f"checkpoint:{checkpoint_kind}"),
                ChallengeSubType.CHECKPOINT.value,
            )
        detection = access_challenge.classify_response(
            text,
            status=status,
            url=url,
            extra_captcha=extra_captcha,
            extra_captcha_url=extra_captcha_url,
            extra_rate_limit=extra_rate_limit,
            extra_access_denied=extra_access_denied,
        )
        sub_type = ChallengeSubType.UNKNOWN.value
        if detection.status is AccessStatus.CAPTCHA:
            low = (text or "").lower()
            if any(m in low for m in _RECAPTCHA_MARKERS):
                sub_type = ChallengeSubType.RECAPTCHA.value
            elif any(m in low for m in _HCAPTCHA_MARKERS):
                sub_type = ChallengeSubType.HCAPTCHA.value
            elif any(m in low for m in _TURNSTILE_MARKERS):
                sub_type = ChallengeSubType.TURNSTILE.value
        return detection, sub_type


detector = CaptchaDetector()

__all__ = ["CaptchaDetector", "detector"]
