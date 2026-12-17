"""Centralized CAPTCHA/anti-bot challenge detection, bounded recovery, and
human-verification hand-off, shared by every platform engine.

See docs/CAPTCHA_SYSTEM.md for the architecture and operator runbook.
"""

from __future__ import annotations

CAPTCHA_CHALLENGES = "captcha_challenges"
ANOMALY_EVENTS = "anomaly_events"
PLATFORM_BASELINES = "platform_baselines"
INTERVENTION_EVENTS = "intervention_events"

__all__ = ["CAPTCHA_CHALLENGES", "ANOMALY_EVENTS", "PLATFORM_BASELINES", "INTERVENTION_EVENTS"]
