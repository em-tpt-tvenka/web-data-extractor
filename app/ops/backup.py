"""Manual + scheduled MongoDB backups, run via `docker exec` (mongodump
lives inside the container, so no MongoDB Database Tools install is needed
on the host) and verified beyond a bare exit code before being trusted.
"""

from __future__ import annotations

import gzip
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from app.core.config import settings
from app.core.logging import get_logger
from app.ops.docker_util import docker_exec, internal_root_uri
from app.ops.lock import OpsLockHeldError, ops_lock
from app.ops.runs import finish_run, start_run

_log = get_logger("ops.backup")


def _check_gzip_integrity(path: Path) -> bool:
    try:
        with gzip.open(path, "rb") as f:
            while f.read(1024 * 1024):
                pass
        return True
    except (OSError, EOFError, gzip.BadGzipFile):
        return False


async def _verify_archive(filename: str) -> tuple[bool, str]:
    host_path = Path(settings.backup_dir) / filename
    if not host_path.exists():
        return False, "archive file missing on host after mongodump reported success"
    if not _check_gzip_integrity(host_path):
        return False, "gzip integrity check failed (truncated or corrupt archive)"

    root_uri = internal_root_uri()
    rc, _out, err = await docker_exec(
        "mongorestore", f"--uri={root_uri}", f"--archive=/backups/{filename}", "--gzip", "--dryRun",
    )
    if rc != 0:
        return False, f"mongorestore --dryRun failed: {err.strip()[:2000]}"

    scratch_db = f"{settings.mongo_db}_verify_{datetime.now(UTC).strftime('%H%M%S')}"
    rc, _out, err = await docker_exec(
        "mongorestore", f"--uri={root_uri}", f"--archive=/backups/{filename}", "--gzip",
        f"--nsFrom={settings.mongo_db}.*", f"--nsTo={scratch_db}.*",
    )
    if rc != 0:
        return False, f"scratch restore failed: {err.strip()[:2000]}"

    try:
        source_counts = await _collection_counts(root_uri, settings.mongo_db)
        scratch_counts = await _collection_counts(root_uri, scratch_db)
    except Exception as exc:  # noqa: BLE001 -- surfaced as a verify failure, not a crash
        source_counts = scratch_counts = None
        count_error = str(exc)
    else:
        count_error = None

    # A leftover scratch db doesn't invalidate the backup -- cleanup failure is logged, not fatal.
    rc, _out, err = await docker_exec(
        "mongosh", root_uri, "--quiet", "--eval",
        f"db.getSiblingDB('{scratch_db}').dropDatabase()",
    )
    if rc != 0:
        _log.warning("event=backup_scratch_cleanup_failed db=%s error=%s", scratch_db, err.strip()[:500])

    if count_error is not None:
        return False, f"post-restore count check failed: {count_error[:1000]}"
    if source_counts != scratch_counts:
        return False, f"count mismatch after scratch restore: source={source_counts} scratch={scratch_counts}"

    return True, ""


async def _collection_counts(root_uri: str, db_name: str) -> dict[str, int]:
    script = (
        f"const d = db.getSiblingDB('{db_name}'); const out = {{}}; "
        "d.getCollectionNames().forEach(c => { out[c] = d.getCollection(c).countDocuments(); }); "
        "print(JSON.stringify(out));"
    )
    rc, out, err = await docker_exec("mongosh", root_uri, "--quiet", "--eval", script)
    if rc != 0:
        raise RuntimeError(f"count query failed for db={db_name}: {err.strip()[:500]}")
    return json.loads(out.strip().splitlines()[-1])


async def run_backup(trigger: Literal["manual", "scheduled"] = "manual") -> dict:
    try:
        async with ops_lock():
            return await _run_backup_locked(trigger)
    except OpsLockHeldError:
        return {"status": "skipped", "reason": "a backup or restore is already in progress"}


async def _run_backup_locked(trigger: str) -> dict:
    ts = datetime.now(UTC).strftime("%Y-%m-%d_%H-%M-%S")
    filename = f"database_backup_{ts}.archive.gz"
    run_id = await start_run("backup", trigger, filename=filename)
    _log.info("event=backup_started trigger=%s filename=%s", trigger, filename)

    rc, _out, err = await docker_exec(
        "mongodump", f"--uri={internal_root_uri()}", f"--db={settings.mongo_db}",
        f"--archive=/backups/{filename}", "--gzip",
    )
    if rc != 0:
        error = f"mongodump failed: {err.strip()[:2000]}"
        await finish_run(run_id, "failed", error=error)
        _log.error("event=backup_failed filename=%s error=%s", filename, error)
        return {"status": "failed", "filename": filename, "error": error}

    ok, error = await _verify_archive(filename)
    if not ok:
        await finish_run(run_id, "verify_failed", error=error)
        _log.error("event=backup_verify_failed filename=%s error=%s", filename, error)
        return {"status": "verify_failed", "filename": filename, "error": error}

    size_bytes = (Path(settings.backup_dir) / filename).stat().st_size
    await finish_run(run_id, "success", size_bytes=size_bytes)
    _log.info("event=backup_succeeded filename=%s size_bytes=%d", filename, size_bytes)
    return {"status": "success", "filename": filename, "size_bytes": size_bytes}
