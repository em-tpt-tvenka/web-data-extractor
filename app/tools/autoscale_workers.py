"""Scales the local Celery scrape-worker pool between a min and max count,
based on live job backlog (tasks queued + tasks currently running) -- so you
don't have to guess and manually start/stop a fixed number of `celery
worker` processes (see README.md's single-worker start command) as load
changes.

This script owns a fleet of worker processes it starts itself, each with a
hostname prefixed ``autoscale-`` -- it only ever starts/stops those, never a
worker you started yourself in another terminal. It always keeps at least
``worker_autoscale_min`` of its own workers running, even at zero load (so a
freshly-dispatched job isn't stuck waiting for a cold-started worker), and
never exceeds ``worker_autoscale_max``. If you also run your own manual
workers alongside this script, their active tasks still count toward the
backlog this script measures -- it just won't start as many of its own.

Requires job_executor=celery and a reachable Redis broker (same .env this
app's API/workers already use).

Usage::

    python -m app.tools.autoscale_workers
    python -m app.tools.autoscale_workers --min 2 --max 8 --poll 10

Stop with Ctrl+C -- every managed worker is given a warm shutdown (finish
its current task, then exit) before this process exits.
"""

from __future__ import annotations

import argparse
import os
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field

import redis

from app.core.config import settings
from app.core.logging import get_logger
from app.workers.celery_app import celery_app

_log = get_logger("autoscaler")
_HOSTNAME_PREFIX = "autoscale"


@dataclass
class ManagedWorker:
    index: int
    hostname: str
    process: subprocess.Popen
    started_at: float = field(default_factory=time.monotonic)


def _redis_client() -> "redis.Redis":
    return redis.from_url(settings.celery_broker_url)


def _pending_count(client: "redis.Redis", queues: list[str]) -> int:
    try:
        return sum(client.llen(q) for q in queues)
    except Exception:
        _log.warning("event=autoscale_redis_unreachable")
        return 0


def _active_hosts() -> dict[str, int]:
    """Hostname -> number of tasks it's currently executing, across every
    connected worker (managed by this script or not). Empty dict (not an
    error) if no worker answers in time."""
    try:
        active = celery_app.control.inspect(timeout=3).active() or {}
    except Exception:
        _log.warning("event=autoscale_inspect_failed")
        return {}
    return {host: len(tasks) for host, tasks in active.items()}


def _spawn_worker(index: int, queues: str) -> ManagedWorker:
    hostname = f"{_HOSTNAME_PREFIX}-{index}@{socket.gethostname()}"
    cmd = [
        sys.executable, "-m", "celery", "-A", "app.workers.celery_app", "worker",
        f"--loglevel={settings.worker_autoscale_loglevel}",
        f"--pool={settings.worker_autoscale_pool}",
        "-Q", queues,
        "-n", hostname,
    ]
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    process = subprocess.Popen(cmd, creationflags=creationflags)
    _log.info("event=autoscale_worker_started index=%d hostname=%s pid=%d", index, hostname, process.pid)
    return ManagedWorker(index=index, hostname=hostname, process=process)


def _stop_worker(worker: ManagedWorker) -> None:
    """Warm shutdown (finish the current task, then exit): CTRL_BREAK on
    Windows, SIGTERM elsewhere -- both are Celery's documented warm-shutdown
    signal. Falls back to a hard kill if it doesn't exit in time."""
    try:
        if os.name == "nt":
            worker.process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            worker.process.send_signal(signal.SIGTERM)
        worker.process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        _log.warning("event=autoscale_worker_force_kill index=%d pid=%d", worker.index, worker.process.pid)
        worker.process.kill()
        worker.process.wait(timeout=10)
    _log.info("event=autoscale_worker_stopped index=%d pid=%d", worker.index, worker.process.pid)


def _reap_dead(managed: dict[int, ManagedWorker]) -> None:
    """Drops bookkeeping for any managed worker that died/crashed on its
    own, so the next cycle's scale-up correctly counts it as gone."""
    for idx in [i for i, w in managed.items() if w.process.poll() is not None]:
        _log.warning("event=autoscale_worker_died index=%d pid=%d", idx, managed[idx].process.pid)
        managed.pop(idx)


def _reconcile(managed: dict[int, ManagedWorker], desired: int, queues: str, next_index: list[int]) -> None:
    current = len(managed)
    if desired > current:
        for _ in range(desired - current):
            idx = next_index[0]
            next_index[0] += 1
            managed[idx] = _spawn_worker(idx, queues)
        return
    if desired < current:
        to_stop = current - desired
        active = _active_hosts()
        now = time.monotonic()
        # Only idle (no active task) workers that have been up for at least
        # the grace period are scale-down candidates -- never one mid-task,
        # never one that just started. A --pool=solo worker executing a task
        # is single-threaded and can't answer this inspect() control-plane
        # ping at all (see app.orchestrator.engine's heartbeat-ticker
        # comment) -- its hostname is then simply absent from `active`,
        # which must NOT be read the same as "replied with 0 active tasks".
        # Treating "no reply" as idle was killing busy workers mid-scrape
        # every poll cycle, which Celery's task_acks_late then redelivered
        # to a fresh worker -- restarting the whole scrape (new browser, new
        # CAPTCHA) and re-exporting, over and over, for the same job_id.
        candidates = [
            w for w in managed.values()
            if active.get(w.hostname) == 0
            and (now - w.started_at) >= settings.worker_autoscale_idle_grace_seconds
        ]
        candidates.sort(key=lambda w: w.started_at)  # stop the oldest-idle first
        for worker in candidates[:to_stop]:
            _stop_worker(worker)
            managed.pop(worker.index)


def run(min_workers: int, max_workers: int, poll_seconds: float, queues: str) -> None:
    if min_workers < 0 or max_workers < max(1, min_workers):
        raise ValueError(f"invalid min/max: min={min_workers} max={max_workers}")
    _log.info("event=autoscale_start min=%d max=%d poll=%.1fs queues=%s",
              min_workers, max_workers, poll_seconds, queues)
    client = _redis_client()
    queue_list = [q.strip() for q in queues.split(",") if q.strip()]
    managed: dict[int, ManagedWorker] = {}
    next_index = [0]
    stopping = False

    def _handle_sigint(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, _handle_sigint)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_sigint)

    try:
        # Bring the pool up to the floor immediately rather than waiting for
        # the first poll cycle to notice zero workers are running.
        _reconcile(managed, min_workers, queues, next_index)
        while not stopping:
            for _ in range(int(poll_seconds)):
                if stopping:
                    break
                time.sleep(1)
            if stopping:
                break
            _reap_dead(managed)
            pending = _pending_count(client, queue_list)
            active_total = sum(_active_hosts().values())
            load = pending + active_total
            desired = max(min_workers, min(max_workers, load))
            if desired != len(managed):
                _log.info("event=autoscale_reconcile pending=%d active=%d load=%d "
                          "current=%d desired=%d", pending, active_total, load, len(managed), desired)
            _reconcile(managed, desired, queues, next_index)
    finally:
        _log.info("event=autoscale_shutdown stopping=%d managed_workers", len(managed))
        for worker in list(managed.values()):
            _stop_worker(worker)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min", type=int, default=settings.worker_autoscale_min)
    parser.add_argument("--max", type=int, default=settings.worker_autoscale_max)
    parser.add_argument("--poll", type=float, default=settings.worker_autoscale_poll_seconds)
    parser.add_argument("--queues", type=str, default=settings.worker_autoscale_queues)
    args = parser.parse_args()
    run(args.min, args.max, args.poll, args.queues)


if __name__ == "__main__":
    main()
