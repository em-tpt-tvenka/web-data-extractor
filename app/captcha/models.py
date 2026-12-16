from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class ChallengeState(str, Enum):
    """The 11-state lifecycle of one challenge instance. Lives only on the
    CaptchaChallenge document -- the job's own JobStatus stays coarse
    (see JobStatus.waiting_for_verification in app.schemas.scraping)."""

    DETECTED = "DETECTED"
    CLASSIFIED = "CLASSIFIED"
    AUTO_RECOVERY = "AUTO_RECOVERY"
    WAITING_FOR_HUMAN = "WAITING_FOR_HUMAN"
    VERIFICATION_IN_PROGRESS = "VERIFICATION_IN_PROGRESS"
    VERIFICATION_COMPLETED = "VERIFICATION_COMPLETED"
    RESUMING = "RESUMING"
    RESOLVED = "RESOLVED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"
    CANCELLED = "CANCELLED"


# States a job/operator should treat as "still being worked" -- never a dead
# end. An operator-facing list of "pending" challenges is exactly this set.
NON_TERMINAL_STATES = frozenset({
    ChallengeState.DETECTED, ChallengeState.CLASSIFIED, ChallengeState.AUTO_RECOVERY,
    ChallengeState.WAITING_FOR_HUMAN, ChallengeState.VERIFICATION_IN_PROGRESS,
    ChallengeState.RESUMING,
})
TERMINAL_STATES = frozenset({
    ChallengeState.VERIFICATION_COMPLETED, ChallengeState.RESOLVED, ChallengeState.FAILED,
    ChallengeState.TIMED_OUT, ChallengeState.CANCELLED,
})
# Terminal states where the block was NEVER actually cleared (as opposed to
# RESOLVED/VERIFICATION_COMPLETED, which mean a human or auto-recovery
# genuinely cleared it). Used by the orchestrator to detect, after
# adapter.scrape() returns *without raising*, whether a platform engine
# quietly swallowed an unresolved CAPTCHA/access-restriction as a soft
# "stop early, keep partial results" signal -- so the job is never reported
# as a clean `completed` when access was actually never restored.
UNRESOLVED_TERMINAL_STATES = frozenset({
    ChallengeState.FAILED, ChallengeState.TIMED_OUT, ChallengeState.CANCELLED,
})


class ChallengeSubType(str, Enum):
    """Finer-grained classification *within* AccessStatus.CAPTCHA -- purely
    informational (shown to the operator); it never changes which recovery
    strategy is permitted."""

    RECAPTCHA = "recaptcha"
    HCAPTCHA = "hcaptcha"
    TURNSTILE = "turnstile"
    CHECKPOINT = "checkpoint"  # Instagram/Twitter account checkpoint, OTP, email confirmation...
    UNKNOWN = "unknown"


class RecoveryStrategy(str, Enum):
    """The only two legitimate automated responses to a detected challenge.
    There is deliberately no "solve"/"bypass" member anywhere in this system:
    it never attempts to defeat a CAPTCHA, only to back off or hand off to a
    human at the real, visible browser window."""

    RETRY_WITH_BACKOFF = "retry_with_backoff"
    WAIT_FOR_HUMAN = "wait_for_human"


class CaptchaUnresolvedError(RuntimeError):
    """Raised when a challenge could not be cleared this attempt: headless
    with nobody to hand off to, or a human wait that timed out / was
    cancelled. Callers treat this exactly like today's per-platform
    BlockedError/LoginRequired for retry purposes -- the job attempt fails,
    the existing auto-retry loop in orchestrator.engine still applies."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AnomalySeverity(str, Enum):
    """Severity of a Layer 2/3 anomaly event -- deliberately coarser than the
    CAPTCHA lifecycle above, since these are suspicions, not confirmed
    challenges."""

    INFO = "INFO"
    WARNING = "WARNING"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class AnomalyType(str, Enum):
    """Layer 2 (silent/soft block) and Layer 3 (anomaly monitoring)
    classifications. None of these are a confirmed CAPTCHA/challenge -- that
    distinction (see ChallengeState above) is preserved on purpose."""

    POSSIBLE_SOFT_BLOCK = "POSSIBLE_SOFT_BLOCK"
    EMPTY_RESULT_ANOMALY = "EMPTY_RESULT_ANOMALY"
    INCOMPLETE_CONTENT = "INCOMPLETE_CONTENT"
    RESPONSE_TIME_ANOMALY = "RESPONSE_TIME_ANOMALY"
    REPEATED_ACCESS_RESTRICTION = "REPEATED_ACCESS_RESTRICTION"
    JOB_LEVEL_FAILURE_SPIKE = "JOB_LEVEL_FAILURE_SPIKE"


@dataclass
class AnomalyEvent:
    """One anomaly observation. Not a job-blocking state -- purely
    observability + operator escalation, recorded in the ``anomaly_events``
    collection (separate from ``captcha_challenges``)."""

    event_id: str
    platform: str
    job_id: str
    anomaly_type: str
    severity: str
    expected_value: str | None = None
    observed_value: str | None = None
    evidence: str = ""
    recommended_action: str = ""
    status: str = "open"  # open / acknowledged / resolved
    created_at: datetime = field(default_factory=utcnow)

    def to_doc(self) -> dict[str, Any]:
        return {
            "_id": self.event_id,
            "event_id": self.event_id,
            "platform": self.platform,
            "job_id": self.job_id,
            "anomaly_type": self.anomaly_type,
            "severity": self.severity,
            "expected_value": self.expected_value,
            "observed_value": self.observed_value,
            "evidence": self.evidence,
            "recommended_action": self.recommended_action,
            "status": self.status,
            "created_at": self.created_at,
        }

    @classmethod
    def from_doc(cls, doc: dict[str, Any]) -> AnomalyEvent:
        return cls(
            event_id=doc["event_id"],
            platform=doc["platform"],
            job_id=doc["job_id"],
            anomaly_type=doc["anomaly_type"],
            severity=doc["severity"],
            expected_value=doc.get("expected_value"),
            observed_value=doc.get("observed_value"),
            evidence=doc.get("evidence", ""),
            recommended_action=doc.get("recommended_action", ""),
            status=doc.get("status", "open"),
            created_at=doc.get("created_at") or utcnow(),
        )


@dataclass
class CaptchaChallenge:
    """One challenge instance. A job can accumulate more than one over its
    life (e.g. two separate CAPTCHAs on two different products)."""

    challenge_id: str
    job_id: str
    platform: str
    challenge_type: str  # an access_challenge.AccessStatus value
    sub_type: str = ChallengeSubType.UNKNOWN.value
    state: str = ChallengeState.DETECTED.value
    reason: str = ""
    detected_at: datetime = field(default_factory=utcnow)
    classified_at: datetime | None = None
    resolved_at: datetime | None = None
    attempts: int = 0
    wait_deadline_at: datetime | None = None
    # "auto_detected" (wait_for_clear/verification caught it itself) or
    # "operator_confirmed" (an operator marked it resolved via CLI/API).
    resolution_method: str | None = None
    notes: str | None = None

    def to_doc(self) -> dict[str, Any]:
        return {
            "_id": self.challenge_id,
            "challenge_id": self.challenge_id,
            "job_id": self.job_id,
            "platform": self.platform,
            "challenge_type": self.challenge_type,
            "sub_type": self.sub_type,
            "state": self.state,
            "reason": self.reason,
            "detected_at": self.detected_at,
            "classified_at": self.classified_at,
            "resolved_at": self.resolved_at,
            "attempts": self.attempts,
            "wait_deadline_at": self.wait_deadline_at,
            "resolution_method": self.resolution_method,
            "notes": self.notes,
        }

    @classmethod
    def from_doc(cls, doc: dict[str, Any]) -> CaptchaChallenge:
        return cls(
            challenge_id=doc["challenge_id"],
            job_id=doc["job_id"],
            platform=doc["platform"],
            challenge_type=doc["challenge_type"],
            sub_type=doc.get("sub_type", ChallengeSubType.UNKNOWN.value),
            state=doc.get("state", ChallengeState.DETECTED.value),
            reason=doc.get("reason", ""),
            detected_at=doc.get("detected_at") or utcnow(),
            classified_at=doc.get("classified_at"),
            resolved_at=doc.get("resolved_at"),
            attempts=doc.get("attempts", 0),
            wait_deadline_at=doc.get("wait_deadline_at"),
            resolution_method=doc.get("resolution_method"),
            notes=doc.get("notes"),
        )


__all__ = [
    "ChallengeState", "NON_TERMINAL_STATES", "TERMINAL_STATES", "UNRESOLVED_TERMINAL_STATES",
    "ChallengeSubType", "RecoveryStrategy", "CaptchaUnresolvedError", "CaptchaChallenge", "utcnow",
    "AnomalySeverity", "AnomalyType", "AnomalyEvent",
]
