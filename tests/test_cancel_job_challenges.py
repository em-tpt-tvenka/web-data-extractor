"""Cancelling a job closes its open verification requests, including when the
job itself already finished (the normal case for a headless worker)."""

from __future__ import annotations

import asyncio

import pytest

from app.captcha.models import CaptchaChallenge, ChallengeState
from app.captcha.state_repository import state_repository
from app.core.config import settings
from app.orchestrator.cancellation import _CANCEL_REQUESTED
from app.orchestrator.job_manager import JobManager
from app.schemas.scraping import _INSTAGRAM_REQUEST_EXAMPLE, JobStatus


@pytest.mark.parametrize("before, after", [
    (JobStatus.completed_with_warnings, "completed_with_warnings"),
    (JobStatus.access_restricted, "access_restricted"),
    (JobStatus.queued, "cancelled"),
    (JobStatus.waiting_for_verification, "waiting_for_verification"),  # stops cooperatively
])
def test_cancel_job_closes_its_open_challenges(monkeypatch, tmp_path, before, after):
    monkeypatch.setattr(settings, "use_mongodb", False)
    monkeypatch.setattr(settings, "jobs_dir", str(tmp_path / "jobs"))
    monkeypatch.setattr(settings, "job_executor", "inline")

    async def go():
        manager = JobManager()
        for job_id in ("job_a", "job_b"):
            await manager.jobs.create(job_id, "instagram", _INSTAGRAM_REQUEST_EXAMPLE)
            await manager.jobs.mark_status(job_id, before)
            await state_repository.create(CaptchaChallenge(
                challenge_id=f"cap_{job_id}", job_id=job_id, platform="instagram",
                challenge_type="CAPTCHA_REQUIRED", state=ChallengeState.WAITING_FOR_HUMAN.value,
            ))

        job = await manager.cancel_job("job_a")

        assert job.status.value == after
        assert (await state_repository.get("cap_job_a")).state == "CANCELLED"
        assert [c.job_id for c in await state_repository.pending()] == ["job_b"]

    try:
        asyncio.run(go())
    finally:
        _CANCEL_REQUESTED.discard("job_a")
