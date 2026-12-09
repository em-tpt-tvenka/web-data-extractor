"""use_mongodb=False: a job runs end to end with no MongoDB, results land in
local JSON/Excel and job status in local_data/jobs. MongoDB is pointed at a dead
address so any leftover Mongo call fails the test."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from app.core.config import settings
from app.platforms.base import ScrapeResult
from app.platforms.instagram import parsing
from app.platforms.registry import get_adapter
from app.schemas.scraping import ScrapeJobRequest, _INSTAGRAM_REQUEST_EXAMPLE

from tests.test_instagram import V1_CAROUSEL


@pytest.fixture
def local_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "use_mongodb", False)
    monkeypatch.setattr(settings, "mongo_uri", "mongodb://127.0.0.1:1")
    monkeypatch.setattr(settings, "mongo_timeout_ms", 300)
    monkeypatch.setattr(settings, "jobs_dir", str(tmp_path / "jobs"))
    monkeypatch.setattr(settings, "export_dir", str(tmp_path / "exports"))
    monkeypatch.setattr(settings, "job_executor", "inline")
    monkeypatch.setattr(settings, "export_json", True)
    monkeypatch.setattr(settings, "export_excel", True)

    adapter = get_adapter("instagram")

    async def fake_scrape(request, options, run_id):
        post = parsing.parse_media_item(V1_CAROUSEL)
        post["scraped_at"] = "2026-12-01T00:00:00+00:00"
        return ScrapeResult(raw_products=[post], run_meta={"actual": {"products_kept": 1}})

    monkeypatch.setattr(adapter, "scrape", fake_scrape)
    return tmp_path


def test_job_runs_without_mongodb(local_mode: Path, monkeypatch):
    from app.orchestrator.job_manager import JobManager
    from app.orchestrator.engine import Orchestrator

    # create without dispatching, then run the orchestrator directly
    monkeypatch.setattr(JobManager, "_dispatch", staticmethod(lambda job_id: None))

    async def flow():
        manager = JobManager()
        request = ScrapeJobRequest.model_validate(_INSTAGRAM_REQUEST_EXAMPLE)
        created = await manager.create_job(request)
        await Orchestrator().run_job(created.job_id)
        return created.job_id, await manager.get_job(created.job_id)

    job_id, status = asyncio.run(flow())
    assert status.status.value == "completed", status.error
    assert status.records_written == 1
    assert (local_mode / "jobs" / f"{job_id}.json").exists()

    json_path = Path(status.exports["json"])
    assert json_path.parent == local_mode / "exports" / "instagram"
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert len(data) == 1 and data[0]["source"]["source_item_id"] == "C1abcDEF234"
    assert data[0]["tenant"]["tenant_id"].startswith("ten_")       # local provisioning worked
    assert Path(status.exports["excel"]).exists()
    assert (local_mode / "provisioning.json").exists()
