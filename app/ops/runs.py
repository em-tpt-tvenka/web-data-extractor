from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from app.ops import OPS_RUNS
from app.storage.database import get_db

Status = Literal["running", "success", "verify_failed", "failed"]
Kind = Literal["backup", "restore"]


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


async def start_run(kind: Kind, trigger: str, **extra: Any) -> str:
    db = get_db()
    doc = {
        "kind": kind,
        "trigger": trigger,
        "status": "running",
        "started_at": now_iso(),
        "completed_at": None,
        "error": None,
        **extra,
    }
    result = await db[OPS_RUNS].insert_one(doc)
    return str(result.inserted_id)


async def finish_run(run_id: str, status: Status, **extra: Any) -> None:
    from bson import ObjectId

    db = get_db()
    await db[OPS_RUNS].update_one(
        {"_id": ObjectId(run_id)},
        {"$set": {"status": status, "completed_at": now_iso(), **extra}},
    )


async def latest_successful_backup() -> dict | None:
    db = get_db()
    return await db[OPS_RUNS].find_one(
        {"kind": "backup", "status": "success"}, sort=[("started_at", -1)]
    )


async def successful_backups() -> list[dict]:
    db = get_db()
    cursor = db[OPS_RUNS].find({"kind": "backup", "status": "success"}).sort("started_at", -1)
    return [doc async for doc in cursor]
