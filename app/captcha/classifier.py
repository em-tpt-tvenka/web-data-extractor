from __future__ import annotations

from app.captcha.models import RecoveryStrategy
from app.captcha.strategy_registry import PlatformCaptchaProfile
from app.platforms.access_challenge import AccessStatus, DetectionResult


class CaptchaClassifier:
    """Decides which recovery strategy a detected challenge is eligible for,
    given a platform's registered profile. Never offers a "solve"/"bypass"
    strategy -- a CAPTCHA is always WAIT_FOR_HUMAN; only RATE_LIMITED/
    ACCESS_DENIED are ever eligible for RETRY_WITH_BACKOFF, and only when the
    platform's profile permits it."""

    @staticmethod
    def strategy_for(
        detection: DetectionResult, profile: PlatformCaptchaProfile,
    ) -> RecoveryStrategy:
        if (
            detection.status in (AccessStatus.RATE_LIMITED, AccessStatus.ACCESS_DENIED)
            and RecoveryStrategy.RETRY_WITH_BACKOFF in profile.permitted_strategies
        ):
            return RecoveryStrategy.RETRY_WITH_BACKOFF
        return RecoveryStrategy.WAIT_FOR_HUMAN


classifier = CaptchaClassifier()

__all__ = ["CaptchaClassifier", "classifier"]
