from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta

from app.captcha.classifier import classifier
from app.captcha.detector import detector
from app.captcha.event_repository import InterventionEventRepository, event_repository
from app.captcha.models import (
    CaptchaChallenge,
    CaptchaUnresolvedError,
    ChallengeState,
    InterventionEvent,
    InterventionEventType,
    RecoveryStrategy,
    utcnow,
)
from app.captcha.notification_service import CaptchaNotificationService, notification_service
from app.captcha.recovery_engine import CaptchaRecoveryEngine, recovery_engine
from app.captcha.state_repository import CaptchaStateRepository, state_repository
from app.captcha.strategy_registry import CaptchaStrategyRegistry, registry
from app.captcha.verification_service import CaptchaVerificationService, verification_service
from app.core import identifiers
from app.core.config import settings
from app.core.logging import get_logger
from app.orchestrator import platform_locks
from app.platforms import challenge_resolution
from app.schemas.scraping import JobStatus
from app.storage.repositories.job_repository import JobRepository

_log = get_logger("captcha.job_coordinator")


async def _always_clear() -> bool:
    """Used only when the caller gave no ``wait_for_clear`` callback: there is
    no automated way to re-check, so an operator's "resolved" action is
    trusted as-is. Documented as a known limitation (see docs/CAPTCHA_SYSTEM.md)."""
    return True


class CaptchaJobCoordinator:
    """The single coroutine every platform engine calls, replacing the four
    duplicated bespoke "wait for manual solve" implementations. Mirrors
    ``challenge_resolution.resolve()``'s existing ``wait_for_clear`` callback
    contract so Alibaba/Amazon/Samsung's call sites change minimally."""

    def __init__(
        self,
        *,
        repo: CaptchaStateRepository | None = None,
        notifier: CaptchaNotificationService | None = None,
        verifier: CaptchaVerificationService | None = None,
        recovery: CaptchaRecoveryEngine | None = None,
        strategy_registry: CaptchaStrategyRegistry | None = None,
        jobs: JobRepository | None = None,
        events: InterventionEventRepository | None = None,
    ) -> None:
        self._repo = repo or state_repository
        self._notifier = notifier or notification_service
        self._verifier = verifier or verification_service
        self._recovery = recovery or recovery_engine
        self._registry = strategy_registry or registry
        self._jobs = jobs or JobRepository()
        self._events = events or event_repository
        # Serializes the "is there already a pending challenge for this
        # job/platform/type?" check against the "create one" branch below --
        # without it, two concurrent callers (e.g. two products scraped at
        # once, each independently hitting a block at nearly the same
        # moment) can both see "no existing pending challenge" before either
        # has finished creating one, each minting its own challenge_id. Keyed
        # per (job_id, platform, intervention_type) so unrelated challenges
        # never wait on each other.
        self._dedup_locks: dict[tuple[str, str, str], asyncio.Lock] = {}

    async def handle_challenge(
        self,
        *,
        platform: str,
        job_id: str,
        page_text: str | None = None,
        status_code: int | None = None,
        url: str = "",
        headless: bool,
        wait_for_clear: Callable[[], Awaitable[bool]] | None = None,
        checkpoint_kind: str | None = None,
        attempt: int = 1,
        max_retries: int = 0,
        cancel_requested: Callable[[], Awaitable[bool]] | None = None,
        wait_seconds: float | None = None,
        notify_only: bool = False,
    ) -> bool:
        """Returns True once clear (or if nothing was blocking in the first
        place). Raises CaptchaUnresolvedError if genuinely stuck: headless
        with no one to hand off to, a human wait that timed out, or
        cancellation observed mid-wait. ``wait_seconds`` overrides
        ``settings.captcha_wait_seconds`` for this call (each platform's own
        EngineConfig.captcha_wait_seconds, same as before migration).
        ``notify_only=True`` is for a headless caller that has an *out-of-band*
        way for a human to resolve this later (today: Instagram's "Log in now"
        action, which opens a real browser from the API process instead of the
        headless worker) -- the challenge is still created, notified, and left
        WAITING_FOR_HUMAN for that other flow to resolve, but this call returns
        immediately (raising) since nothing in this process can wait on it."""
        profile = self._registry.get(platform)
        detection, sub_type, intervention_type = detector.detect(
            text=page_text, status=status_code, url=url,
            extra_captcha=profile.extra_captcha, extra_captcha_url=profile.extra_captcha_url,
            extra_rate_limit=profile.extra_rate_limit, extra_access_denied=profile.extra_access_denied,
            checkpoint_kind=checkpoint_kind,
        )
        if not detection.blocked:
            return True

        lock_key = (job_id, platform, intervention_type)
        lock = self._dedup_locks.setdefault(lock_key, asyncio.Lock())
        async with lock:
            existing = await self._existing_pending(job_id, platform, intervention_type)
            if existing is not None:
                # Same job/platform/type already has a live, unresolved challenge
                # (e.g. Alibaba re-detecting the same CAPTCHA every ~30s while a
                # human hasn't cleared it yet) -- reuse it instead of minting a
                # fresh challenge_id every time. Without this, each detection
                # created a brand-new Action Center entry, so the frontend popup
                # (keyed by challenge_id) looked like it "wouldn't dismiss": the
                # human was in fact dismissing each one, but a new, different one
                # kept appearing seconds later.
                challenge_id = existing.challenge_id
                already_notified = existing.state != ChallengeState.CLASSIFIED.value
                _log.info("event=captcha_duplicate_suppressed platform=%s job_id=%s challenge_id=%s type=%s",
                          platform, job_id, challenge_id, intervention_type)
            else:
                already_notified = False
                challenge_id = identifiers.challenge_id()
                challenge = CaptchaChallenge(
                    challenge_id=challenge_id, job_id=job_id, platform=platform,
                    challenge_type=intervention_type, sub_type=sub_type, reason=detection.reason, url=url,
                )
                await self._repo.create(challenge)
                await self._repo.set_state(challenge_id, ChallengeState.CLASSIFIED.value, classified_at=utcnow())
                await self._record_event(
                    challenge_id, job_id, platform, InterventionEventType.CHALLENGE_DETECTED.value,
                    {"challenge_type": intervention_type, "sub_type": sub_type, "reason": detection.reason},
                )
                _log.warning("event=captcha_detected platform=%s job_id=%s challenge_id=%s type=%s sub_type=%s",
                             platform, job_id, challenge_id, intervention_type, sub_type)

        strategy = classifier.strategy_for(detection, profile)
        if strategy is RecoveryStrategy.RETRY_WITH_BACKOFF:
            return await self._auto_recovery(challenge_id, detection, platform, job_id, attempt, max_retries)
        if notify_only:
            return await self._notify_only(challenge_id, platform, job_id, intervention_type, wait_seconds,
                                            already_notified=already_notified)
        return await self._wait_for_human(
            challenge_id, platform, job_id, headless=headless, wait_for_clear=wait_for_clear,
            cancel_requested=cancel_requested, wait_seconds=wait_seconds, intervention_type=intervention_type,
            already_notified=already_notified,
        )

    async def _existing_pending(
        self, job_id: str, platform: str, intervention_type: str,
    ) -> CaptchaChallenge | None:
        try:
            candidates = await self._repo.pending(job_id=job_id)
        except Exception:
            return None
        for c in candidates:
            if c.platform == platform and c.challenge_type == intervention_type:
                return c
        return None

    async def _record_event(
        self, challenge_id: str, job_id: str, platform: str, event_type: str, details: dict,
    ) -> None:
        try:
            await self._events.create(InterventionEvent(
                event_id=identifiers.intervention_event_id(), job_id=job_id, challenge_id=challenge_id,
                platform=platform, event_type=event_type, details=details,
            ))
        except Exception:
            _log.exception("event=intervention_event_record_failed challenge_id=%s event_type=%s",
                            challenge_id, event_type)

    async def _auto_recovery(
        self, challenge_id: str, detection, platform: str, job_id: str, attempt: int, max_retries: int,
    ) -> bool:
        await self._repo.set_state(challenge_id, ChallengeState.AUTO_RECOVERY.value)
        result = await self._recovery.attempt_backoff(
            detection, attempt=attempt, max_retries=max_retries, platform=platform, job_id=job_id,
        )
        if result.strategy is challenge_resolution.RecoveryStrategy.STOP_PERMANENT:
            await self._repo.set_state(challenge_id, ChallengeState.FAILED.value, resolved_at=utcnow(),
                                        notes=result.reason)
            raise CaptchaUnresolvedError(result.reason or f"{platform}: exhausted retries")
        # RETRY_WITH_BACKOFF: the backoff/sleep already happened inside resolve();
        # the caller's own retry loop performs the next attempt.
        await self._repo.set_state(challenge_id, ChallengeState.RESOLVED.value, resolved_at=utcnow(),
                                    resolution_method="auto_recovery")
        return True

    async def _notify_only(
        self, challenge_id: str, platform: str, job_id: str, intervention_type: str,
        wait_seconds: float | None, *, already_notified: bool = False,
    ) -> bool:
        if already_notified:
            # A still-pending challenge for this exact (job_id, platform,
            # intervention_type) was already created, notified and left
            # WAITING_FOR_HUMAN by an earlier call -- every re-detection of
            # the SAME still-blocked page/host (Alibaba re-checks a blocked
            # seller's feedback page repeatedly while a human hasn't cleared
            # it yet) must still fail this attempt, but must NOT mint another
            # INTERVENTION_CREATED/JOB_PAUSED/notify/USER_NOTIFIED burst for a
            # challenge the human was already told about -- that's what
            # turned one real block into 15+ repeated prompts/events for the
            # same challenge_id.
            raise CaptchaUnresolvedError(
                f"{platform}: still waiting on a previously-notified CAPTCHA challenge -- resolve from "
                "CAPTCHA & Access (e.g. \"Log in now\"), then retry the job"
            )
        if wait_seconds is None:
            wait_seconds = settings.captcha_ttl_overrides.get(intervention_type, settings.captcha_wait_seconds)
        deadline_at = utcnow() + timedelta(seconds=wait_seconds)
        await self._repo.set_state(
            challenge_id, ChallengeState.WAITING_FOR_HUMAN.value, wait_deadline_at=deadline_at,
        )
        await self._record_event(
            challenge_id, job_id, platform, InterventionEventType.INTERVENTION_CREATED.value,
            {"challenge_type": intervention_type, "wait_seconds": wait_seconds},
        )
        await self._record_event(challenge_id, job_id, platform, InterventionEventType.JOB_PAUSED.value, {})
        challenge = await self._repo.get(challenge_id)
        if challenge is not None:
            await self._notifier.notify(challenge)
            await self._record_event(challenge_id, job_id, platform,
                                      InterventionEventType.USER_NOTIFIED.value, {})
        # This job attempt still fails right away -- there is no live browser
        # in this process to keep waiting in. The challenge itself stays
        # WAITING_FOR_HUMAN (visible in the Action Center/popup, time-bounded
        # by the usual TTL sweep) for the out-of-band flow to resolve and
        # retry the job once a human has acted.
        raise CaptchaUnresolvedError(
            f"{platform}: no visible browser in this worker to hand off to -- resolve from "
            "CAPTCHA & Access (e.g. \"Log in now\"), then retry the job"
        )

    async def _wait_for_human(
        self, challenge_id: str, platform: str, job_id: str, *, headless: bool,
        wait_for_clear: Callable[[], Awaitable[bool]] | None,
        cancel_requested: Callable[[], Awaitable[bool]] | None,
        wait_seconds: float | None,
        intervention_type: str,
        already_notified: bool = False,
    ) -> bool:
        if headless or wait_for_clear is None:
            reason = ("headless; no visible browser to hand off to" if headless
                      else "no clearance check available")
            await self._repo.set_state(challenge_id, ChallengeState.FAILED.value, resolved_at=utcnow(),
                                        notes=reason)
            await self._record_event(challenge_id, job_id, platform,
                                      InterventionEventType.INTERVENTION_FAILED.value, {"reason": reason})
            raise CaptchaUnresolvedError(reason)

        if wait_seconds is None:
            wait_seconds = settings.captcha_ttl_overrides.get(intervention_type, settings.captcha_wait_seconds)
        if already_notified:
            # Same challenge already created/notified/left WAITING_FOR_HUMAN
            # by an earlier call for this exact (job_id, platform,
            # intervention_type) -- a second concurrent/re-entrant caller
            # just waits on its resolution too, without re-running the
            # create-event/notify sequence again (see _notify_only's
            # matching guard for the full rationale).
            pass
        else:
            deadline_at = utcnow() + timedelta(seconds=wait_seconds)
            await self._repo.set_state(
                challenge_id, ChallengeState.WAITING_FOR_HUMAN.value, wait_deadline_at=deadline_at,
            )
            await self._record_event(
                challenge_id, job_id, platform, InterventionEventType.INTERVENTION_CREATED.value,
                {"challenge_type": intervention_type, "wait_seconds": wait_seconds},
            )
            await self._record_event(challenge_id, job_id, platform, InterventionEventType.JOB_PAUSED.value, {})
            challenge = await self._repo.get(challenge_id)
            if challenge is not None:
                await self._notifier.notify(challenge)
                await self._record_event(challenge_id, job_id, platform,
                                          InterventionEventType.USER_NOTIFIED.value, {})
        await self._mark_job_status(job_id, JobStatus.waiting_for_verification)

        try:
            result = await self._wait_loop(
                challenge_id, platform, job_id, wait_for_clear, cancel_requested, wait_seconds,
            )
        except CaptchaUnresolvedError as exc:
            doc = await self._repo.get(challenge_id)
            event_type = {
                ChallengeState.TIMED_OUT.value: InterventionEventType.INTERVENTION_TIMED_OUT.value,
                ChallengeState.CANCELLED.value: InterventionEventType.INTERVENTION_CANCELLED.value,
            }.get(doc.state if doc else None, InterventionEventType.INTERVENTION_FAILED.value)
            await self._record_event(challenge_id, job_id, platform, event_type, {"reason": str(exc)})
            raise
        finally:
            # Whatever happened (resolved, timed out, cancelled, failed), the
            # job is no longer *waiting* -- run_job's own retry/terminal-status
            # logic takes over immediately after this call returns or raises.
            await self._mark_job_status(job_id, JobStatus.running)
        await self._record_event(challenge_id, job_id, platform,
                                  InterventionEventType.AUTHENTICATION_SUCCEEDED.value, {})
        await self._record_event(challenge_id, job_id, platform,
                                  InterventionEventType.JOB_RESUMED.value, {})
        return result

    async def _mark_job_status(self, job_id: str, status: JobStatus) -> None:
        try:
            await self._jobs.mark_status(job_id, status)
        except Exception:
            _log.exception("event=captcha_job_status_update_failed job_id=%s status=%s", job_id, status.value)

    async def _wait_loop(
        self, challenge_id: str, platform: str, job_id: str,
        wait_for_clear: Callable[[], Awaitable[bool]],
        cancel_requested: Callable[[], Awaitable[bool]] | None,
        wait_seconds: float,
    ) -> bool:
        poll_interval = settings.captcha_poll_interval_seconds
        async with platform_locks.temporarily_release(platform):
            deadline = time.monotonic() + wait_seconds
            is_clear = wait_for_clear or _always_clear
            while time.monotonic() < deadline:
                if cancel_requested is not None and await cancel_requested():
                    await self._repo.set_state(challenge_id, ChallengeState.CANCELLED.value,
                                                resolved_at=utcnow())
                    raise CaptchaUnresolvedError("cancelled by request while waiting on a CAPTCHA")

                doc = await self._repo.get(challenge_id)
                if doc is not None and doc.state == ChallengeState.FAILED.value:
                    raise CaptchaUnresolvedError(doc.notes or "operator marked unresolved")
                if doc is not None and doc.state == ChallengeState.CANCELLED.value:
                    raise CaptchaUnresolvedError("cancelled by operator")
                operator_signalled = doc is not None and doc.resolution_method == "operator_confirmed"

                auto_signalled = False
                try:
                    auto_signalled = await wait_for_clear()
                except Exception as exc:
                    _log.warning("event=captcha_clearance_check_failed platform=%s error=%s", platform, exc)

                if operator_signalled or auto_signalled:
                    await self._repo.set_state(challenge_id, ChallengeState.VERIFICATION_IN_PROGRESS.value)
                    if await self._verifier.verify(is_clear):
                        method = "operator_confirmed" if operator_signalled else "auto_detected"
                        await self._repo.set_state(
                            challenge_id, ChallengeState.VERIFICATION_COMPLETED.value,
                            resolved_at=utcnow(), resolution_method=method,
                        )
                        break
                    # False alarm -- reset the operator's signal and keep waiting;
                    # never trust a single check over the auto-detect path either.
                    if operator_signalled:
                        await self._repo.update(challenge_id, resolution_method=None)
                    await self._repo.set_state(challenge_id, ChallengeState.WAITING_FOR_HUMAN.value)

                await asyncio.sleep(poll_interval)
            else:
                await self._repo.set_state(challenge_id, ChallengeState.TIMED_OUT.value, resolved_at=utcnow())
                raise CaptchaUnresolvedError(f"{platform}: CAPTCHA not cleared within {wait_seconds}s")

            await self._repo.set_state(challenge_id, ChallengeState.RESUMING.value)
        # platform lock reacquired here (temporarily_release's __aexit__)
        await self._repo.set_state(challenge_id, ChallengeState.RESOLVED.value, resolved_at=utcnow())
        _log.info("event=captcha_resolved platform=%s job_id=%s challenge_id=%s", platform, job_id, challenge_id)
        return True


job_coordinator = CaptchaJobCoordinator()

__all__ = ["CaptchaJobCoordinator", "job_coordinator"]
