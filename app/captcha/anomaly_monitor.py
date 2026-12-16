from __future__ import annotations

from app.captcha.anomaly_repository import anomaly_repository, baseline_repository
from app.captcha.models import AnomalyEvent, AnomalySeverity, AnomalyType
from app.captcha.notification_service import notification_service
from app.core.config import settings
from app.core.identifiers import anomaly_event_id
from app.core.logging import get_logger

_log = get_logger("captcha.anomaly")

# Substrings that mark a job-ending exception as an access restriction rather
# than an ordinary bug/timeout -- purely a label on the anomaly event, never
# used to change what gets retried (that stays orchestrator.engine's own
# _NON_RETRYABLE_MARKERS / CaptchaUnresolvedError handling, unchanged).
_ACCESS_RESTRICTION_MARKERS = (
    "captcha", "blocked", "checkpoint", "rate-limit", "ratelimited",
    "access denied", "forbidden", "unresolved", "cancelled by",
)


class AnomalyMonitor:
    """Layer 2 (silent/soft block detection) + Layer 3 (lightweight anomaly
    monitoring), operating independently of every platform engine: the only
    inputs are a finished job's own product count / elapsed time / outcome,
    read by ``app.orchestrator.engine`` at its single shared post-scrape
    checkpoint. No platform-specific code is touched to wire this in.

    This is observability + operator escalation only -- it never pauses or
    retries a job itself (per-page mid-scrape pausing would need per-platform
    loop instrumentation, out of scope for this pass; see
    docs/CAPTCHA_SYSTEM.md's known limitations)."""

    async def evaluate_scrape_result(
        self, *, platform: str, job_id: str, products_found: int,
    ) -> AnomalyEvent | None:
        if not settings.anomaly_monitoring_enabled:
            return None
        baseline = await baseline_repository.get(platform)
        recent: list[int] = baseline.get("recent_product_counts") or []
        samples = len(recent)
        avg = (sum(recent) / samples) if samples else None

        event: AnomalyEvent | None = None
        if products_found == 0:
            streak = int(baseline.get("consecutive_empty_results", 0)) + 1
            baseline["consecutive_empty_results"] = streak
            # A platform whose own recent history is already mostly empty
            # (avg ~ 0) returning empty again is not suspicious -- e.g. a
            # genuinely rare product. Only flag when history says otherwise.
            if samples >= settings.anomaly_baseline_min_samples and (avg or 0) > 0:
                severity = (
                    AnomalySeverity.HIGH
                    if streak >= settings.anomaly_max_consecutive_empty_results
                    else AnomalySeverity.WARNING
                )
                event = self._build(
                    platform=platform, job_id=job_id,
                    anomaly_type=AnomalyType.EMPTY_RESULT_ANOMALY, severity=severity,
                    expected_value=f"~{avg:.1f} products (rolling avg of last {samples})",
                    observed_value="0 products",
                    evidence=f"{streak} consecutive empty result(s) for platform={platform}",
                    recommended_action=(
                        "Investigate for a possible soft block before assuming the product "
                        "genuinely has no results; review recent run_meta/warnings."
                    ),
                )
        else:
            baseline["consecutive_empty_results"] = 0
            if (
                samples >= settings.anomaly_baseline_min_samples and avg
                and products_found < avg * (1 - settings.anomaly_empty_result_drop_ratio)
            ):
                event = self._build(
                    platform=platform, job_id=job_id,
                    anomaly_type=AnomalyType.INCOMPLETE_CONTENT, severity=AnomalySeverity.WARNING,
                    expected_value=f"~{avg:.1f} products (rolling avg of last {samples})",
                    observed_value=f"{products_found} products",
                    evidence=f"extraction volume dropped more than "
                             f"{settings.anomaly_empty_result_drop_ratio:.0%} below baseline",
                    recommended_action="Check for a partial/degraded page before trusting this result.",
                )
            recent.append(products_found)
            baseline["recent_product_counts"] = recent[-settings.anomaly_baseline_window:]

        baseline["consecutive_failures"] = 0  # a completed scrape is a success, regardless of count
        await baseline_repository.put(platform, baseline)
        if event is not None:
            await self._record(event)
        return event

    async def evaluate_response_time(
        self, *, platform: str, job_id: str, elapsed_seconds: float,
    ) -> AnomalyEvent | None:
        if not settings.anomaly_monitoring_enabled:
            return None
        baseline = await baseline_repository.get(platform)
        samples: list[float] = baseline.get("response_time_samples") or []
        event: AnomalyEvent | None = None
        if len(samples) >= settings.anomaly_response_time_min_samples:
            avg = sum(samples) / len(samples)
            if avg > 0 and elapsed_seconds > avg * settings.anomaly_response_time_spike_multiplier:
                event = self._build(
                    platform=platform, job_id=job_id,
                    anomaly_type=AnomalyType.RESPONSE_TIME_ANOMALY, severity=AnomalySeverity.INFO,
                    expected_value=f"~{avg:.1f}s (rolling avg of last {len(samples)})",
                    observed_value=f"{elapsed_seconds:.1f}s",
                    evidence="job took substantially longer than this platform's recent average",
                    recommended_action="Informational -- a performance signal, not a confirmed block.",
                )
        samples.append(elapsed_seconds)
        baseline["response_time_samples"] = samples[-settings.anomaly_baseline_window:]
        await baseline_repository.put(platform, baseline)
        if event is not None:
            await self._record(event)
        return event

    async def evaluate_job_exception(
        self, *, platform: str, job_id: str, exc: Exception,
    ) -> AnomalyEvent | None:
        if not settings.anomaly_monitoring_enabled:
            return None
        baseline = await baseline_repository.get(platform)
        streak = int(baseline.get("consecutive_failures", 0)) + 1
        baseline["consecutive_failures"] = streak
        await baseline_repository.put(platform, baseline)

        if streak < settings.anomaly_consecutive_failure_threshold:
            return None  # a single/occasional failure isn't an anomaly by itself

        # CRITICAL when more than one platform is simultaneously stuck at or
        # above the threshold -- a signal broader than one platform's own run.
        affected_platforms = await self._platforms_at_or_above_failure_threshold()
        severity = AnomalySeverity.CRITICAL if len(affected_platforms) > 1 else AnomalySeverity.HIGH
        text = str(exc).lower()
        anomaly_type = (
            AnomalyType.REPEATED_ACCESS_RESTRICTION
            if any(marker in text for marker in _ACCESS_RESTRICTION_MARKERS)
            else AnomalyType.JOB_LEVEL_FAILURE_SPIKE
        )
        event = self._build(
            platform=platform, job_id=job_id, anomaly_type=anomaly_type, severity=severity,
            expected_value="job completes", observed_value=f"{streak} consecutive failed attempt(s)",
            evidence=str(exc)[:300],
            recommended_action=(
                f"{len(affected_platforms)} platform(s) currently failing repeatedly "
                f"({', '.join(sorted(affected_platforms))}); review before resubmitting jobs."
                if severity is AnomalySeverity.CRITICAL
                else "Review this platform before resubmitting jobs against it."
            ),
        )
        await self._record(event)
        return event

    async def _platforms_at_or_above_failure_threshold(self) -> set[str]:
        """Cheap cross-platform CRITICAL check: no separate aggregation store,
        just the per-platform baseline docs this monitor already maintains."""
        from app.schemas.scraping import Platform
        threshold = settings.anomaly_consecutive_failure_threshold
        affected: set[str] = set()
        for plat in Platform:
            baseline = await baseline_repository.get(plat.value)
            if int(baseline.get("consecutive_failures", 0)) >= threshold:
                affected.add(plat.value)
        return affected

    @staticmethod
    def _build(*, platform: str, job_id: str, anomaly_type: AnomalyType, severity: AnomalySeverity,
               expected_value: str, observed_value: str, evidence: str,
               recommended_action: str) -> AnomalyEvent:
        return AnomalyEvent(
            event_id=anomaly_event_id(), platform=platform, job_id=job_id,
            anomaly_type=anomaly_type.value, severity=severity.value,
            expected_value=expected_value, observed_value=observed_value,
            evidence=evidence, recommended_action=recommended_action,
        )

    async def _record(self, event: AnomalyEvent) -> None:
        try:
            await anomaly_repository.create(event)
        except Exception:
            _log.exception("event=anomaly_record_failed event_id=%s", event.event_id)
        _log.info("event=anomaly_detected event_id=%s platform=%s job_id=%s type=%s severity=%s",
                   event.event_id, event.platform, event.job_id, event.anomaly_type, event.severity)
        if event.severity in (AnomalySeverity.HIGH.value, AnomalySeverity.CRITICAL.value):
            await notification_service.notify_anomaly(event)


anomaly_monitor = AnomalyMonitor()

__all__ = ["AnomalyMonitor", "anomaly_monitor"]
