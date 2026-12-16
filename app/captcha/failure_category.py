from __future__ import annotations

from enum import Enum

from app.captcha.models import AnomalyEvent, AnomalyType, CaptchaChallenge, ChallengeSubType
from app.platforms.access_challenge import AccessStatus
from app.platforms.net_routing import NetworkRouteError


class FailureCategory(str, Enum):
    """Finer-grained-than-JobStatus classification of *why* a job didn't
    cleanly complete, surfaced in execution_meta.failure_category for operator
    reporting. Purely a label -- it never changes retry/recovery behavior,
    which stays app.orchestrator.engine's own isinstance/marker-based logic
    (_is_non_retryable / _status_for_exception)."""

    CAPTCHA_REQUIRED = "CAPTCHA_REQUIRED"
    AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
    RATE_LIMITED = "RATE_LIMITED"
    ACCESS_DENIED = "ACCESS_DENIED"
    NETWORK_ERROR = "NETWORK_ERROR"
    DNS_ERROR = "DNS_ERROR"
    TIMEOUT = "TIMEOUT"
    POSSIBLE_SOFT_BLOCK = "POSSIBLE_SOFT_BLOCK"
    TECHNICAL_ERROR = "TECHNICAL_ERROR"


# A checkpoint-type challenge (ChallengeSubType.CHECKPOINT) is used by several
# platforms for two genuinely different things: Alibaba's own slider/
# "punish-component" CAPTCHA (a visual puzzle) and Instagram/Twitter's account
# checkpoint/OTP/email-confirmation step (a credential/identity step, no
# puzzle to solve) -- both pass checkpoint_kind to force CAPTCHA
# classification, so `sub_type` alone can't tell them apart. The free-text
# `reason` each platform supplies is the only distinguishing signal available
# without changing what any platform engine passes in; this is a best-effort
# label for reporting only, not a classification the recovery logic depends on.
_AUTH_REASON_MARKERS = (
    "login", "otp", "one-time", "verification_code", "email", "phone",
    "account", "no_active_session", "post_password", "credential",
)


def classify_challenge(challenge: CaptchaChallenge) -> FailureCategory:
    """A confirmed, persisted CaptchaChallenge always wins over exception-text
    guessing -- it already carries the real detector's verdict."""
    if challenge.challenge_type == AccessStatus.RATE_LIMITED.value:
        return FailureCategory.RATE_LIMITED
    if challenge.challenge_type == AccessStatus.ACCESS_DENIED.value:
        return FailureCategory.ACCESS_DENIED
    if challenge.challenge_type == AccessStatus.CAPTCHA.value:
        if challenge.sub_type in (
            ChallengeSubType.RECAPTCHA.value, ChallengeSubType.HCAPTCHA.value,
            ChallengeSubType.TURNSTILE.value,
        ):
            return FailureCategory.CAPTCHA_REQUIRED
        reason = (challenge.reason or "").lower()
        if any(marker in reason for marker in _AUTH_REASON_MARKERS):
            return FailureCategory.AUTHENTICATION_REQUIRED
        return FailureCategory.CAPTCHA_REQUIRED
    return FailureCategory.TECHNICAL_ERROR


_DNS_MARKERS = (
    "err_name_not_resolved", "err_internet_disconnected", "name or service not known",
    "nodename nor servname", "getaddrinfo failed", "dns",
)
_TIMEOUT_MARKERS = ("timeout", "timed out", "err_timed_out", "err_connection_timed_out")


def classify_exception(exc: Exception) -> FailureCategory:
    """Best-effort classification of a raised exception when no
    CaptchaChallenge document exists for it (a raw Playwright navigation/
    connection error) -- reporting only, never used to decide whether to
    retry (that stays app.orchestrator.engine._is_non_retryable)."""
    if isinstance(exc, NetworkRouteError):
        return FailureCategory.NETWORK_ERROR
    text = str(exc).lower()
    if any(marker in text for marker in _DNS_MARKERS):
        return FailureCategory.DNS_ERROR
    if any(marker in text for marker in _TIMEOUT_MARKERS):
        return FailureCategory.TIMEOUT
    if "net::err_" in text:
        return FailureCategory.NETWORK_ERROR
    return FailureCategory.TECHNICAL_ERROR


def classify_anomaly(event: AnomalyEvent) -> FailureCategory | None:
    """Only the two anomaly types that mean "results look suspiciously
    restricted" map to a failure category -- RESPONSE_TIME_ANOMALY and the
    failure-spike types are informational/already covered by JobStatus.failed,
    not a soft-block signal on their own."""
    if event.anomaly_type in (AnomalyType.EMPTY_RESULT_ANOMALY.value, AnomalyType.INCOMPLETE_CONTENT.value):
        return FailureCategory.POSSIBLE_SOFT_BLOCK
    return None


__all__ = ["FailureCategory", "classify_challenge", "classify_exception", "classify_anomaly"]
