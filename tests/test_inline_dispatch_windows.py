"""Inline jobs on Windows must run on a loop that can start subprocesses
(Playwright launches Chrome), even when the server runs a SelectorEventLoop
as uvicorn --reload does."""

from __future__ import annotations

import asyncio
import sys
import threading

import pytest

from app.orchestrator.job_manager import JobManager

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows event-loop behaviour")


def test_inline_job_can_spawn_subprocess_under_selector_loop(monkeypatch):
    done = threading.Event()
    result: dict = {}

    async def fake_run_inline(job_id: str) -> None:
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-c", "print('ok')", stdout=asyncio.subprocess.PIPE)
            out, _ = await proc.communicate()
            result["out"] = out.decode().strip()
            result["loop"] = type(asyncio.get_running_loop()).__name__
        except Exception as exc:  # pragma: no cover - the failure being guarded against
            result["error"] = repr(exc)
        finally:
            done.set()

    monkeypatch.setattr(JobManager, "_run_inline", staticmethod(fake_run_inline))

    async def server_side():  # what an API handler does under uvicorn --reload
        JobManager._dispatch_inline("job_test")

    loop = asyncio.SelectorEventLoop()
    try:
        loop.run_until_complete(server_side())
    finally:
        loop.close()
    assert done.wait(30), "job thread did not finish"
    assert result.get("out") == "ok", result
    assert result["loop"] == "ProactorEventLoop"
