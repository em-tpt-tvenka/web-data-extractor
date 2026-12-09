from __future__ import annotations

from datetime import UTC, datetime

from app.core.config import settings
from app.core.logging import get_logger
from app.ops.backup import run_backup
from app.ops.docker_util import docker_exec, internal_root_uri
from app.ops.lock import OpsLockHeldError, ops_lock
from app.ops.runs import finish_run, start_run

_log = get_logger("ops.restore")


async def run_restore(
    archive_filename: str,
    target_db: str | None = None,
    collection: str | None = None,
    overwrite_live: bool = False,
    confirm: bool = False,
) -> dict:
    """archive_filename is relative to settings.backup_dir (as produced by
    app.ops.backup.run_backup), never an arbitrary host/container path."""
    if overwrite_live and not confirm:
        return {"status": "rejected", "reason": "overwrite_live requires confirm=True"}
    try:
        async with ops_lock():
            return await _run_restore_locked(archive_filename, target_db, collection, overwrite_live)
    except OpsLockHeldError:
        return {"status": "skipped", "reason": "a backup or restore is already in progress"}


async def _run_restore_locked(
    archive_filename: str, target_db: str | None, collection: str | None, overwrite_live: bool,
) -> dict:
    target = settings.mongo_db if overwrite_live else (
        target_db or f"{settings.mongo_db}_restore_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}"
    )
    archive_container_path = f"/backups/{archive_filename}"
    run_id = await start_run(
        "restore", "manual", archive=archive_filename, target_db=target, collection=collection,
    )
    _log.info("event=restore_started archive=%s target_db=%s overwrite_live=%s",
              archive_filename, target, overwrite_live)

    if overwrite_live:
        safety = await run_backup("manual")
        if safety.get("status") != "success":
            error = f"pre-restore safety backup did not succeed: {safety}"
            await finish_run(run_id, "failed", error=error)
            _log.error("event=restore_aborted reason=safety_backup_failed")
            return {"status": "failed", "error": error}

    root_uri = internal_root_uri()
    args = ["mongorestore", f"--uri={root_uri}", f"--archive={archive_container_path}", "--gzip"]
    if overwrite_live:
        args.append("--drop")
    if collection:
        args.append(f"--nsInclude={settings.mongo_db}.{collection}")
        if target != settings.mongo_db:
            args += [f"--nsFrom={settings.mongo_db}.{collection}",
                     f"--nsTo={target}.{collection}"]
    elif target != settings.mongo_db:
        args += [f"--nsFrom={settings.mongo_db}.*", f"--nsTo={target}.*"]

    rc, _out, err = await docker_exec(*args)
    if rc != 0:
        error = f"mongorestore failed: {err.strip()[:2000]}"
        await finish_run(run_id, "failed", error=error)
        _log.error("event=restore_failed error=%s", error)
        return {"status": "failed", "error": error}

    await finish_run(run_id, "success", target_db=target)
    _log.info("event=restore_succeeded target_db=%s", target)
    return {"status": "success", "target_db": target}
