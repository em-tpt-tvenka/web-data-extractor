
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from app.core.config import settings
from app.core.logging import get_logger
from app.ops.lock import OpsLockHeldError, ops_lock
from app.ops.runs import OPS_RUNS, successful_backups
from app.storage.database import get_db

_log = get_logger("ops.retention")


def _keep_run_ids(runs: list[dict]) -> set[str]:
    """Keep the newest run in each tier's N most recent day/week/month buckets."""
    keep: set[str] = set()
    if runs:
        keep.add(str(runs[0]["_id"]))  # last known-good backup, unconditionally

    for limit, fmt in (
        (settings.backup_retention_daily, "%Y-%m-%d"),
        (settings.backup_retention_weekly, "%G-W%V"),
        (settings.backup_retention_monthly, "%Y-%m"),
    ):
        kept_buckets: dict[str, str] = {}  # bucket key -> newest run id in it
        for run in runs:
            key = datetime.fromisoformat(run["started_at"]).strftime(fmt)
            if key not in kept_buckets and len(kept_buckets) < limit:
                kept_buckets[key] = str(run["_id"])
        keep.update(kept_buckets.values())
    return keep


async def run_retention_cleanup() -> dict:
    try:
        async with ops_lock():
            return await _run_retention_cleanup_locked()
    except OpsLockHeldError:
        return {"status": "skipped", "reason": "a backup or restore is already in progress"}


async def _run_retention_cleanup_locked() -> dict:
    runs = await successful_backups()  # newest-first
    keep_ids = _keep_run_ids(runs)
    deleted: list[str] = []

    for run in runs:
        run_id = str(run["_id"])
        if run_id in keep_ids:
            continue
        filename = run.get("filename")
        path = Path(settings.backup_dir) / filename if filename else None
        if path and path.exists():
            path.unlink()
        deleted.append(filename or run_id)
        _log.info("event=backup_retention_deleted filename=%s", filename)

    if deleted:
        db = get_db()
        await db[OPS_RUNS].delete_many(
            {"_id": {"$in": [r["_id"] for r in runs if str(r["_id"]) not in keep_ids]}}
        )

    _log.info(
        "event=retention_cleanup_done kept=%d deleted=%d", len(keep_ids), len(deleted)
    )
    return {"status": "success", "kept": len(keep_ids), "deleted": deleted}
