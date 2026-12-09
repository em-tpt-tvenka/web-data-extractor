from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class AccessStatus(str, Enum):
    NORMAL = "normal"
    CAPTCHA = "captcha"
    ACCESS_DENIED = "access_denied"
    RATE_LIMITED = "rate_limited"


@dataclass(frozen=True)
class DetectionResult:
    status: AccessStatus
    reason: str = ""

    @property
    def blocked(self) -> bool:
        return self.status is not AccessStatus.NORMAL


# reCAPTCHA / slider / "type what you see" style challenges.
_CAPTCHA_MARKERS = (
    "captcha", "drag the slider", "please complete the security check",
    "complete the challenge", "verify you are human", "verify you're human",
    "robot or human", "are you a human", "enter the characters you see",
    "type the characters you see in this image", "security verification",
    "press & hold", "unusual traffic", "unusual traffic from your network",
)

# A hard rate-limit / "slow down" response: no challenge to clear, just back off.
_RATE_LIMIT_MARKERS = (
    "too many requests", "rate limit exceeded",
    "it's rush hour and traffic is piling up",
    "it&#39;s rush hour and traffic is piling up",
    "503 - service unavailable error",
)

# A flat block/denial page (WAF, Cloudflare interstitial) with no challenge to solve.
_ACCESS_DENIED_MARKERS = (
    "access denied", "access to this page has been denied",
    "pardon our interruption", "request unsuccessful", "forbidden",
    "attention required! | cloudflare", "cf-browser-verification",
    "checking your browser before accessing",
)

# URL substrings that mean a CAPTCHA page even before the body has rendered.
_CAPTCHA_URL_MARKERS = (
    "/errors/validatecaptcha", "_____tmd_____", "/trade/search/verify",
)


def _first_match(text: str | None, markers: tuple[str, ...]) -> str | None:
    low = (text or "").lower()
    for marker in markers:
        if marker in low:
            return marker
    return None


def classify_text(
    text: str | None,
    *,
    extra_captcha: tuple[str, ...] = (),
    extra_rate_limit: tuple[str, ...] = (),
    extra_access_denied: tuple[str, ...] = (),
) -> DetectionResult:
    if match := _first_match(text, _CAPTCHA_MARKERS + extra_captcha):
        return DetectionResult(AccessStatus.CAPTCHA, f"matched {match!r}")
    if match := _first_match(text, _RATE_LIMIT_MARKERS + extra_rate_limit):
        return DetectionResult(AccessStatus.RATE_LIMITED, f"matched {match!r}")
    if match := _first_match(text, _ACCESS_DENIED_MARKERS + extra_access_denied):
        return DetectionResult(AccessStatus.ACCESS_DENIED, f"matched {match!r}")
    return DetectionResult(AccessStatus.NORMAL)


def classify_response(
    text: str | None = None,
    *,
    status: int | None = None,
    url: str = "",
    extra_captcha: tuple[str, ...] = (),
    extra_captcha_url: tuple[str, ...] = (),
    extra_rate_limit: tuple[str, ...] = (),
    extra_access_denied: tuple[str, ...] = (),
) -> DetectionResult:

    if match := _first_match(url, _CAPTCHA_URL_MARKERS + extra_captcha_url):
        return DetectionResult(AccessStatus.CAPTCHA, f"matched url marker {match!r}")
    if status in (429, 503):
        return DetectionResult(AccessStatus.RATE_LIMITED, f"HTTP {status}")
    if status == 403:
        return DetectionResult(AccessStatus.ACCESS_DENIED, f"HTTP {status}")
    return classify_text(
        text, extra_captcha=extra_captcha, extra_rate_limit=extra_rate_limit,
        extra_access_denied=extra_access_denied,
    )
