"""Self-healing job recovery: a Celery-beat-scheduled pass (every 60s, see
app.workers.celery_app's beat_schedule) that redispatches scrape jobs
abandoned by a dead/stale worker, instead of leaving them stuck at
`queued`/`running` forever with no visible error -- the exact incident this
module exists to fix: a worker process reading a stale/different MongoDB
than the one a job was created in silently no-op'd the task, and nothing
ever retried it.

Two situations are treated as "abandoned":
- `queued` for longer than settings.job_queued_timeout_minutes with
  `started_at` still None -- a worker never picked it up at all.
- `running` with no `last_heartbeat_at` update (or, for platforms that don't
  write one, no activity since `started_at`) for longer than
  settings.job_heartbeat_timeout_minutes -- a worker started it and then
  went silent (crashed, or is stuck talking to the wrong database).

Redispatching is safe to do repeatedly because every record write downstream
is idempotent (record_repository.upsert_many) and incremental-capable
platforms (Alibaba/Amazon/BestBuy/Samsung/Walmart) skip products already
flushed by a prior attempt via IncrementalStore's resume_state check -- a
redispatch resumes rather than restarting from scratch for those platforms.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.orchestrator.job_manager import JobManager
from app.schemas.scraping import JobStatus
from app.storage.repositories.job_repository import JobRepository

_log = get_logger("recovery")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def parse_timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        ts = value
    else:
        try:
            ts = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts


def age_minutes(value: Any) -> float | None:
    """Minutes since ``value`` (an ISO string or datetime), or None if
    ``value`` is missing/unparseable. Shared with app.ops.jobs_health so the
    status endpoint and the recovery task agree on what "stale" means."""
    ts = parse_timestamp(value)
    if ts is None:
        return None
    return (_now() - ts).total_seconds() / 60.0


async def recover_stuck_jobs() -> dict:
    """One reconciliation pass. Returns a small summary dict for logging/the
    /ops/jobs-health endpoint -- never raises; a failure here must not take
    down the beat process or stop future scheduled runs."""
    jobs = JobRepository()
    manager = JobManager()
    recovered: list[str] = []
    gave_up: list[str] = []
    checked = 0

    try:
        for doc in await jobs.list_by_status({JobStatus.queued.value}):
            checked += 1
            if doc.get("started_at") is not None:
                continue  # already picked up; not actually stuck at queued
            # last_queued_at (stamped whenever status becomes `queued`, see
            # JobRepository.mark_status) tracks the start of *this* queued
            # spell, not the job's original creation -- a job redispatched by
            # this same function, or retried after a resolved CAPTCHA/login
            # challenge, would otherwise still carry an old created_at and
            # look "stuck_queued" again on the very next pass, even though it
            # was only just re-queued and hasn't had a fair chance to be
            # picked up yet. Falls back to created_at for any document from
            # before this field existed.
            age = age_minutes(doc.get("last_queued_at") or doc.get("created_at"))
            if age is None or age < settings.job_queued_timeout_minutes:
                continue
            await _recover_one(jobs, manager, doc, reason="stuck_queued",
                               detail=f"queued for {age:.1f} min with no worker ever starting it",
                               recovered=recovered, gave_up=gave_up)

        for doc in await jobs.list_by_status({JobStatus.running.value}):
            checked += 1
            heartbeat_age = age_minutes(doc.get("last_heartbeat_at"))
            reference_age = heartbeat_age if heartbeat_age is not None else age_minutes(doc.get("started_at"))
            if reference_age is None or reference_age < settings.job_heartbeat_timeout_minutes:
                continue
            kind = "heartbeat" if heartbeat_age is not None else "started_at (no heartbeat ever recorded)"
            await _recover_one(jobs, manager, doc, reason="stale_heartbeat",
                               detail=f"no activity via {kind} for {reference_age:.1f} min",
                               recovered=recovered, gave_up=gave_up)
    except Exception:
        _log.exception("event=recovery_pass_failed")
        return {"checked": checked, "recovered": recovered, "failed": gave_up, "error": True}

    if recovered or gave_up:
        _log.warning("event=recovery_pass checked=%d recovered=%s failed=%s",
                     checked, recovered, gave_up)
    return {"checked": checked, "recovered": recovered, "failed": gave_up}


async def _recover_one(
    jobs: JobRepository, manager: JobManager, doc: dict, *, reason: str, detail: str,
    recovered: list[str], gave_up: list[str],
) -> None:
    job_id = doc["job_id"]
    recovery_count = doc.get("recovery_count") or 0
    if recovery_count >= settings.job_max_recoveries:
        # Bump the version here too, exactly like a real redispatch does --
        # without it, a still-alive earlier attempt (the one that looked
        # "stuck" but was actually just slow, e.g. under heavy host load)
        # can finish minutes later and clobber this "gave up" write with its
        # own guarded mark_status_if_current_version call, which still
        # matches the not-yet-bumped version -- the exact bug that made a
        # job's status flap between failed and completed after the fact.
        await jobs.bump_execution_version(job_id)
        await jobs.mark_status(
            job_id, JobStatus.failed, finished_at=_now(),
            error=f"exceeded automatic recovery attempts ({settings.job_max_recoveries}): {detail}",
        )
        gave_up.append(job_id)
        _log.warning("event=job_recovery_exhausted job_id=%s reason=%s recovery_count=%d",
                     job_id, reason, recovery_count)
        return

    new_version = await jobs.bump_execution_version(job_id)
    # Plain .update(), not mark_status() -- stamp last_queued_at explicitly
    # here too (see its field comment in JobRepository.create) so this fresh
    # queued spell isn't timed from the job's original (possibly long-past)
    # created_at on the next recovery pass.
    await jobs.update(
        job_id, status=JobStatus.queued.value, started_at=None, last_heartbeat_at=None,
        last_queued_at=_now(), recovery_count=recovery_count + 1,
        error=f"auto-recovered ({reason}): {detail}",
    )
    try:
        manager._dispatch(job_id)
    except Exception as exc:
        await jobs.mark_status(job_id, JobStatus.failed, finished_at=_now(),
                               error=f"recovery redispatch failed: {exc}")
        gave_up.append(job_id)
        _log.error("event=job_recovery_dispatch_failed job_id=%s error=%s", job_id, exc)
        return
    recovered.append(job_id)
    _log.warning("event=job_recovered job_id=%s reason=%s version=%d recovery_count=%d",
                 job_id, reason, new_version, recovery_count + 1)
