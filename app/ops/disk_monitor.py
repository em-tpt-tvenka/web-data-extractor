from __future__ import annotations

import shutil
from pathlib import Path

from app.core.config import settings
from app.core.logging import get_logger

_log = get_logger("ops.disk_monitor")


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


async def check_disk_usage() -> dict:
    mongo_dir = Path(settings.mongo_data_dir)
    backup_dir = Path(settings.backup_dir)
    total, used, free = shutil.disk_usage(mongo_dir if mongo_dir.exists() else Path.cwd().anchor)
    used_pct = (used / total * 100) if total else 0.0

    result = {
        "host_total_bytes": total,
        "host_used_pct": round(used_pct, 1),
        "host_free_bytes": free,
        "mongo_data_bytes": _dir_size_bytes(mongo_dir),
        "backup_bytes": _dir_size_bytes(backup_dir),
    }

    if used_pct >= settings.disk_warn_percent:
        _log.warning(
            "event=disk_warning path=%s used_pct=%.1f free_gb=%.1f threshold_pct=%.1f",
            mongo_dir, used_pct, free / 1e9, settings.disk_warn_percent,
        )
    else:
        _log.info(
            "event=disk_ok path=%s used_pct=%.1f free_gb=%.1f mongo_data_gb=%.2f backup_gb=%.2f",
            mongo_dir, used_pct, free / 1e9,
            result["mongo_data_bytes"] / 1e9, result["backup_bytes"] / 1e9,
        )
    return result
