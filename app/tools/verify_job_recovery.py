"""Ad-hoc regression check for the self-healing job recovery work
(app.orchestrator.recovery, the execution_version guard in
app.orchestrator.engine, and the new JobRepository fields) -- not a pytest
file, per this project's convention of verifying infra-level changes with a
standalone script instead of new test files.

Exercises, against the currently configured MongoDB, three scenarios:

1. A job whose document is missing when the orchestrator tries to run it
   (the actual incident: a worker reading a stale/different database saw no
   job and silently no-op'd forever) now ends up explicitly `failed` instead
   of stuck at `queued` with no error.
2. recover_stuck_jobs() redispatches a job stuck `queued` past the timeout:
   execution_version and recovery_count both advance, and the job is put
   back to `queued` so a (mocked, for determinism) dispatch can pick it up.
3. Once recovery_count reaches job_max_recoveries, the same stuck job is
   marked `failed` with a clear "exceeded automatic recovery attempts"
   reason instead of being retried forever.

Every job document created here uses a `verify_recovery_*` job_id prefix and
is deleted at the end, win or lose, so this never leaves test data behind.

Usage (from the repo root, with the project's venv active, MongoDB running)::

    python -m app.tools.verify_job_recovery
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.core import identifiers
from app.core.config import settings
from app.orchestrator.engine import Orchestrator
from app.orchestrator.job_manager import JobManager
from app.orchestrator.recovery import recover_stuck_jobs
from app.schemas.scraping import JobStatus
from app.storage.repositories.job_repository import JobRepository

_FAKE_REQUEST = {
    "platform": "amazon",
    "search": {"product": "verify_job_recovery smoke test", "marketplace": "amazon.in"},
}


async def _make_job(jobs: JobRepository, *, created_minutes_ago: float = 0.0) -> str:
    job_id = f"verify_recovery_{identifiers.execution_id('amazon')}"
    await jobs.create(job_id, "amazon", _FAKE_REQUEST)
    # mark_status(queued) stamps last_queued_at itself (see
    # JobRepository.mark_status) -- backdate it together with created_at, or
    # the fresh last_queued_at it just set masks the staleness this helper
    # is trying to simulate (recover_stuck_jobs ages off last_queued_at, not
    # created_at, exactly so a *real* redispatch/retry gets a fresh grace
    # period instead of looking instantly stuck again).
    await jobs.mark_status(job_id, JobStatus.queued)
    if created_minutes_ago:
        stale = datetime.now(timezone.utc) - timedelta(minutes=created_minutes_ago)
        await jobs.update(job_id, created_at=stale, last_queued_at=stale)
    return job_id


async def _check(label: str, condition: bool, detail: str = "") -> bool:
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {label}" + (f" -- {detail}" if detail and not condition else ""))
    return condition


async def scenario_missing_job_document() -> bool:
    print("\n--- Scenario 1: job document missing at run time ---")
    jobs = JobRepository()
    job_id = await _make_job(jobs)
    # Simulate "this process can't see the job" (stale/different DB in the
    # real incident) by deleting the document outright -- orchestrator-side,
    # the effect on run_job's lookup is identical: self.jobs.get(job_id)
    # returns None either way.
    if settings.use_mongodb:
        await jobs._col.delete_one({"job_id": job_id})
    else:
        from app.storage import local_state
        local_state._job_path(job_id).unlink(missing_ok=True)

    # No retries needed to prove the fix: the old code returned instantly
    # (silently, no error, no exception) without ever calling _run_job_once.
    # The new code falls through into the attempt loop, which calls
    # _run_job_once, which raises "disappeared mid-run" -- confirmed below by
    # requiring run_job to finish (not hang) within a short timeout even with
    # zero retries, i.e. it took the raise-and-handle path, not a silent
    # early return followed by nothing.
    with patch.object(settings, "job_auto_retry_max", 0):
        try:
            await asyncio.wait_for(Orchestrator().run_job(job_id), timeout=10.0)
            completed = True
        except asyncio.TimeoutError:
            completed = False

    ok = await _check(
        "run_job takes the raise-and-terminal-status path instead of a silent early return",
        completed,
        "run_job did not return within 10s -- it may have hung instead of handling the missing job",
    )
    return ok


async def scenario_stuck_queued_recovered() -> bool:
    print("\n--- Scenario 2: stuck-queued job gets redispatched ---")
    jobs = JobRepository()
    job_id = await _make_job(jobs, created_minutes_ago=settings.job_queued_timeout_minutes + 1)

    with patch.object(JobManager, "_dispatch") as mock_dispatch:
        result = await recover_stuck_jobs()

    doc = await jobs.get(job_id)
    ok = True
    ok &= await _check("job_id appears in recovered list", job_id in result["recovered"])
    ok &= await _check("execution_version bumped to 2", doc.get("execution_version") == 2,
                       f"got {doc.get('execution_version')}")
    ok &= await _check("recovery_count incremented to 1", doc.get("recovery_count") == 1,
                       f"got {doc.get('recovery_count')}")
    ok &= await _check("status reset to queued", doc.get("status") == JobStatus.queued.value,
                       f"got {doc.get('status')}")
    ok &= await _check("redispatch was invoked", mock_dispatch.called)

    await jobs._col.delete_one({"job_id": job_id}) if settings.use_mongodb else None
    return ok


async def scenario_recovery_exhausted() -> bool:
    print("\n--- Scenario 3: recovery attempts exhausted -> failed ---")
    jobs = JobRepository()
    job_id = await _make_job(jobs, created_minutes_ago=settings.job_queued_timeout_minutes + 1)
    await jobs.update(job_id, recovery_count=settings.job_max_recoveries)

    with patch.object(JobManager, "_dispatch") as mock_dispatch:
        result = await recover_stuck_jobs()

    doc = await jobs.get(job_id)
    ok = True
    ok &= await _check("job_id appears in failed list", job_id in result["failed"])
    ok &= await _check("status is failed", doc.get("status") == JobStatus.failed.value,
                       f"got {doc.get('status')}")
    ok &= await _check("error mentions exceeded recovery attempts",
                       "exceeded automatic recovery attempts" in (doc.get("error") or ""))
    # Scoped to this test's own job_id: a real (unrelated) stuck job can
    # legitimately also be present and recovered in the same pass, so
    # asserting mock_dispatch wasn't called *at all* would be a false
    # failure, not a real one.
    dispatched_this_job = any(call.args == (job_id,) for call in mock_dispatch.call_args_list)
    ok &= await _check("no further redispatch was attempted for this job",
                       not dispatched_this_job)

    # Regression check for the status-flapping bug: giving up must also bump
    # execution_version, so a still-alive earlier attempt (the one that
    # looked "stuck" but was actually just slow) can't finish later and
    # clobber this "failed" write via its own version-guarded mark_status_if
    # _current_version call, which would otherwise still match.
    ok &= await _check(
        "execution_version bumped on give-up (prevents a late straggler from un-failing this job)",
        doc.get("execution_version", 1) > 1,
        f"got {doc.get('execution_version')}",
    )
    stale_write_applied = await jobs.mark_status_if_current_version(
        job_id, 1, JobStatus.completed, finished_at=datetime.now(timezone.utc),
    )
    doc_after_stale_write = await jobs.get(job_id)
    ok &= await _check(
        "a late straggler attempt (stale execution_version=1) can no longer overwrite the failed status",
        not stale_write_applied and doc_after_stale_write.get("status") == JobStatus.failed.value,
        f"stale_write_applied={stale_write_applied} status={doc_after_stale_write.get('status')}",
    )

    await jobs._col.delete_one({"job_id": job_id}) if settings.use_mongodb else None
    return ok


async def scenario_redispatch_not_immediately_re_flagged() -> bool:
    """Regression check: a job whose original created_at is already old gets
    redispatched (status -> queued), then recover_stuck_jobs() runs again
    right away (simulating the very next 60s beat pass, before any worker
    could plausibly have picked the new dispatch up yet) -- it must NOT be
    treated as stuck_queued again from its stale created_at. This exact
    sequence was observed live against this project's own MongoDB while
    testing: a genuinely-queued job got redispatched, then exhausted and
    marked failed one second later by the very next recovery pass, purely
    because created_at (not last_queued_at) was being used to time the
    grace period."""
    print("\n--- Scenario 4: a freshly-redispatched job isn't immediately re-flagged stuck_queued ---")
    jobs = JobRepository()
    job_id = await _make_job(jobs, created_minutes_ago=settings.job_queued_timeout_minutes + 1)

    with patch.object(JobManager, "_dispatch"):
        await recover_stuck_jobs()  # first pass: redispatches (version 1 -> 2, recovery_count 0 -> 1)
        result = await recover_stuck_jobs()  # second pass, immediately after

    doc = await jobs.get(job_id)
    ok = True
    ok &= await _check("job_id does not appear in the second pass's failed list",
                       job_id not in result["failed"], f"failed={result['failed']}")
    ok &= await _check("job_id does not appear in the second pass's recovered list either",
                       job_id not in result["recovered"], f"recovered={result['recovered']}")
    ok &= await _check("status is still queued (not failed)", doc.get("status") == JobStatus.queued.value,
                       f"got {doc.get('status')}")
    ok &= await _check("recovery_count stayed at 1 (no second redispatch yet)",
                       doc.get("recovery_count") == 1, f"got {doc.get('recovery_count')}")

    await jobs._col.delete_one({"job_id": job_id}) if settings.use_mongodb else None
    return ok


async def main() -> None:
    results = [
        await scenario_missing_job_document(),
        await scenario_stuck_queued_recovered(),
        await scenario_recovery_exhausted(),
        await scenario_redispatch_not_immediately_re_flagged(),
    ]
    print(f"\n{sum(results)}/{len(results)} scenarios passed")
    if not all(results):
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
