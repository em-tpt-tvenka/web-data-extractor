from __future__ import annotations

from dataclasses import dataclass, field

from app.captcha.models import RecoveryStrategy

_DEFAULT_STRATEGIES = frozenset({RecoveryStrategy.RETRY_WITH_BACKOFF, RecoveryStrategy.WAIT_FOR_HUMAN})


@dataclass(frozen=True)
class PlatformCaptchaProfile:
    extra_captcha: tuple[str, ...] = ()
    extra_captcha_url: tuple[str, ...] = ()
    extra_rate_limit: tuple[str, ...] = ()
    extra_access_denied: tuple[str, ...] = ()
    permitted_strategies: frozenset[RecoveryStrategy] = field(default_factory=lambda: _DEFAULT_STRATEGIES)


class CaptchaStrategyRegistry:
    """Centralizes what today is duplicated per-platform (each engine's own
    ``_EXTRA_CAPTCHA_TEXT``/``_EXTRA_CAPTCHA_URL`` tuples). Platforms import
    their markers *from* here instead of keeping a private copy, closing a
    real duplication gap found during the system audit. There is no
    "auto-solve" strategy registered anywhere -- every profile only ever
    offers RETRY_WITH_BACKOFF and WAIT_FOR_HUMAN."""

    def __init__(self) -> None:
        self._profiles: dict[str, PlatformCaptchaProfile] = {}

    def register(self, platform: str, profile: PlatformCaptchaProfile) -> None:
        self._profiles[platform] = profile

    def get(self, platform: str) -> PlatformCaptchaProfile:
        return self._profiles.get(platform, PlatformCaptchaProfile())


registry = CaptchaStrategyRegistry()

# Moved unchanged from app.platforms.alibaba.engine._EXTRA_CAPTCHA_TEXT/_EXTRA_CAPTCHA_URL.
registry.register("alibaba", PlatformCaptchaProfile(
    extra_captcha=("nc_iconfont-load",),
    extra_captcha_url=("/trade/search/verify",),
))
# Moved unchanged from app.platforms.amazon.parsing._EXTRA_CAPTCHA_TEXT.
registry.register("amazon", PlatformCaptchaProfile(
    extra_captcha=("/errors/validatecaptcha", "api-services-support@amazon.com"),
))
# Samsung has no platform-specific extra markers today (uses the shared baseline as-is).
registry.register("samsung", PlatformCaptchaProfile())
# Moved unchanged from app.platforms.bestbuy.engine._EXTRA_CAPTCHA_TEXT.
registry.register("bestbuy", PlatformCaptchaProfile(extra_captcha=("verify you are",)))
# Moved unchanged from app.platforms.walmart.engine._EXTRA_CAPTCHA_TEXT.
registry.register("walmart", PlatformCaptchaProfile(extra_captcha=("verify your identity", "verify you are")))
# Instagram/Twitter detect their own account-checkpoint/OTP challenges via URL
# path or page-text regex (checkpoint_kind()/_CHALLENGE_RE) rather than the
# shared text-marker list; registered so the registry is a complete map of
# every platform, with no markers to add on top of the shared baseline.
registry.register("instagram", PlatformCaptchaProfile())
registry.register("twitter", PlatformCaptchaProfile())
# Registered so the system is ready for them, but inactive: neither has any
# CAPTCHA handling today to migrate (see the CAPTCHA system migration plan).
registry.register("flipkart", PlatformCaptchaProfile())
registry.register("youtube", PlatformCaptchaProfile())

__all__ = ["PlatformCaptchaProfile", "CaptchaStrategyRegistry", "registry"]
