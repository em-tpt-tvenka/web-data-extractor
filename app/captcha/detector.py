from __future__ import annotations

from app.captcha.models import ChallengeSubType, InterventionType
from app.platforms import access_challenge
from app.platforms.access_challenge import AccessStatus, DetectionResult

# Substring markers for sub-classifying *within* AccessStatus.CAPTCHA. These
# never widen or loosen what counts as blocked -- access_challenge.classify_*
# remains the sole source of truth for that; this only labels CAPTCHAs that
# are already-detected more precisely.
_RECAPTCHA_MARKERS = ("recaptcha", "www.google.com/recaptcha", "grecaptcha")
_HCAPTCHA_MARKERS = ("hcaptcha.com", "h-captcha")
_TURNSTILE_MARKERS = ("challenges.cloudflare.com/turnstile", "cf-turnstile")

# Substring markers used to classify a platform-supplied ``checkpoint_kind``
# label (Instagram's checkpoint description, Twitter's wait-reason code,
# Alibaba's slider-challenge marker, ...) into an InterventionType. Order
# matters -- first match wins -- since e.g. "verification code" is more
# specific than the generic "checkpoint" bucket it would otherwise fall into.
_CHECKPOINT_TYPE_MARKERS: tuple[tuple[tuple[str, ...], InterventionType], ...] = (
    (("slider", "punish_challenge", "captcha"), InterventionType.CAPTCHA_REQUIRED),
    (("verification code", "auth_platform", "otp"), InterventionType.OTP_REQUIRED),
    (("session_expired", "post_password_unresolved"), InterventionType.SESSION_EXPIRED),
    (("log in again", "login_challenge", "no_active_session", "sign-in", "sign in"),
     InterventionType.AUTHENTICATION_REQUIRED),
    (("security checkpoint", "security challenge", "checkpoint"), InterventionType.ACCOUNT_CHECKPOINT),
)


def _classify_checkpoint(checkpoint_kind: str) -> InterventionType:
    """Maps a platform's free-text checkpoint label to a broad intervention
    type. Falls back to ADDITIONAL_VERIFICATION_REQUIRED (e.g. for Instagram's
    "confirm/replace the account's email" labels) -- still a human-actionable
    bucket, just not one of the more specific ones above."""
    low = checkpoint_kind.lower()
    for markers, itype in _CHECKPOINT_TYPE_MARKERS:
        if any(m in low for m in markers):
            return itype
    return InterventionType.ADDITIONAL_VERIFICATION_REQUIRED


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
    ) -> tuple[DetectionResult, str, str]:
        """Returns ``(detection, sub_type, intervention_type)``.
        ``intervention_type`` (an InterventionType value) is what gets
        persisted as ``CaptchaChallenge.challenge_type`` -- it is a strictly
        more specific label than ``detection.status`` (which stays the
        CAPTCHA/ACCESS_DENIED/RATE_LIMITED bucket used only to pick a
        recovery *strategy*, see classifier.strategy_for). ``checkpoint_kind``
        lets a platform's own URL-based classifier (e.g. Instagram's
        ``checkpoint_kind()``) feed a result in directly instead of this
        detector reimplementing platform-specific URL parsing."""
        if checkpoint_kind:
            return (
                DetectionResult(AccessStatus.CAPTCHA, f"checkpoint:{checkpoint_kind}"),
                ChallengeSubType.CHECKPOINT.value,
                _classify_checkpoint(checkpoint_kind).value,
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
        intervention_type = {
            AccessStatus.CAPTCHA: InterventionType.CAPTCHA_REQUIRED,
            AccessStatus.ACCESS_DENIED: InterventionType.ACCESS_RESTRICTED,
            AccessStatus.RATE_LIMITED: InterventionType.RATE_LIMITED,
        }.get(detection.status, InterventionType.ADDITIONAL_VERIFICATION_REQUIRED)
        return detection, sub_type, intervention_type.value


detector = CaptchaDetector()

__all__ = ["CaptchaDetector", "detector"]
