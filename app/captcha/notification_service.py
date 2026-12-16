from __future__ import annotations

from typing import Protocol

from app.captcha.models import AnomalyEvent, CaptchaChallenge
from app.core.logging import get_logger

_log = get_logger("captcha.notification")


class NotificationChannel(Protocol):
    async def notify(self, challenge: CaptchaChallenge) -> None: ...

    async def notify_anomaly(self, event: AnomalyEvent) -> None: ...


class LoggingChannel:
    """Always-on channel: a loud, multi-line console banner naming
    platform/job/challenge type/waiting duration -- not just the single
    ``_log.warning`` line every platform engine logs today."""

    async def notify(self, challenge: CaptchaChallenge) -> None:
        banner = (
            "\n"
            "==================== CAPTCHA REVIEW NEEDED ====================\n"
            f" Platform        : {challenge.platform}\n"
            f" Job ID          : {challenge.job_id}\n"
            f" Challenge       : {challenge.challenge_type} ({challenge.sub_type})\n"
            f" Reason          : {challenge.reason}\n"
            f" Waiting since   : {challenge.detected_at}\n"
            f" Deadline        : {challenge.wait_deadline_at}\n"
            " Action          : solve it in the visible browser window, then run\n"
            "                   `python -m app.tools.captcha_review` to mark it resolved\n"
            "================================================================\n"
        )
        _log.warning("event=captcha_notify platform=%s job_id=%s challenge_id=%s\n%s",
                      challenge.platform, challenge.job_id, challenge.challenge_id, banner)

    async def notify_anomaly(self, event: AnomalyEvent) -> None:
        banner = (
            "\n"
            "==================== ANOMALY DETECTED ====================\n"
            f" Severity        : {event.severity}\n"
            f" Platform        : {event.platform}\n"
            f" Job ID          : {event.job_id}\n"
            f" Type            : {event.anomaly_type}\n"
            f" Expected        : {event.expected_value}\n"
            f" Observed        : {event.observed_value}\n"
            f" Evidence        : {event.evidence}\n"
            f" Recommended     : {event.recommended_action}\n"
            " Action          : `python -m app.tools.captcha_review anomalies` to review\n"
            "============================================================\n"
        )
        _log.warning("event=anomaly_notify platform=%s job_id=%s event_id=%s severity=%s\n%s",
                      event.platform, event.job_id, event.event_id, event.severity, banner)


class DesktopToastChannel:
    """Not implemented in this pass (the user deferred desktop notifications
    to a later iteration -- CLI/log only for now). Left as a defined,
    no-op extension point so adding a real toast library later is adding one
    channel, not changing the rest of the system."""

    async def notify(self, challenge: CaptchaChallenge) -> None:
        raise NotImplementedError("desktop toast notifications are not implemented yet")

    async def notify_anomaly(self, event: AnomalyEvent) -> None:
        raise NotImplementedError("desktop toast notifications are not implemented yet")


class CaptchaNotificationService:
    """Fans out to every enabled channel. A channel that fails to notify must
    never block or fail the challenge-handling flow -- notification is best
    effort, not a precondition for pausing/resuming a job."""

    def __init__(self, channels: list[NotificationChannel] | None = None) -> None:
        self._channels = channels if channels is not None else [LoggingChannel()]

    async def notify(self, challenge: CaptchaChallenge) -> None:
        for channel in self._channels:
            try:
                await channel.notify(challenge)
            except Exception:
                _log.exception("event=captcha_notify_channel_failed channel=%s", type(channel).__name__)

    async def notify_anomaly(self, event: AnomalyEvent) -> None:
        for channel in self._channels:
            try:
                await channel.notify_anomaly(event)
            except Exception:
                _log.exception("event=anomaly_notify_channel_failed channel=%s", type(channel).__name__)


notification_service = CaptchaNotificationService()

__all__ = [
    "NotificationChannel", "LoggingChannel", "DesktopToastChannel",
    "CaptchaNotificationService", "notification_service",
]
