from __future__ import annotations

from collections import Counter

from app.captcha import CAPTCHA_CHALLENGES
from app.captcha.models import ChallengeState
from app.core.config import settings
from app.storage import local_state
from app.storage.database import get_db


class CaptchaMetrics:
    """Lightweight aggregation over captcha_challenges: counts by platform and
    state, and how many ended RESOLVED vs FAILED/TIMED_OUT. Used by the
    operator CLI/API; not a full analytics pipeline."""

    async def summary(self) -> dict:
        if not settings.use_mongodb:
            docs = local_state.captcha_list()
        else:
            docs = await get_db()[CAPTCHA_CHALLENGES].find({}, {"_id": 0}).to_list(length=10_000)

        by_platform: Counter[str] = Counter()
        by_state: Counter[str] = Counter()
        for d in docs:
            by_platform[d.get("platform", "unknown")] += 1
            by_state[d.get("state", "unknown")] += 1

        resolved = by_state.get(ChallengeState.RESOLVED.value, 0)
        failed = by_state.get(ChallengeState.FAILED.value, 0) + by_state.get(ChallengeState.TIMED_OUT.value, 0)
        total_terminal = resolved + failed
        return {
            "total_challenges": len(docs),
            "by_platform": dict(by_platform),
            "by_state": dict(by_state),
            "resolution_rate": (resolved / total_terminal) if total_terminal else None,
        }


metrics = CaptchaMetrics()

__all__ = ["CaptchaMetrics", "metrics"]
