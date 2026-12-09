"""Read-only per-collection document counts + index lists for a given Mongo
URI. Used before/after the Atlas->Docker migration to diff counts/indexes.
The URI is a CLI arg, never read from .env, so an Atlas connection string is
never written into tracked config.

Usage::

    python -m app.tools.db_inventory "mongodb+srv://user:pass@cluster/db" --out atlas_inventory.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from motor.motor_asyncio import AsyncIOMotorClient

from app.core.config import PROJECT_ROOT


async def _inventory(uri: str, db_name: str) -> dict:
    client = AsyncIOMotorClient(uri)
    db = client[db_name]
    out: dict[str, dict] = {}
    for name in await db.list_collection_names():
        count = await db[name].estimated_document_count()
        indexes = sorted((await db[name].index_information()).keys())
        out[name] = {"count": count, "indexes": indexes}
    client.close()
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("uri", help="full mongodb:// or mongodb+srv:// connection string")
    parser.add_argument("db_name")
    parser.add_argument("--out", default=None, help="output JSON path")
    args = parser.parse_args()

    result = asyncio.run(_inventory(args.uri, args.db_name))
    out_path = Path(args.out) if args.out else (
        PROJECT_ROOT / "local_data" / "migration"
        / f"inventory_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}.json"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2))
    print(f"wrote {out_path}")
    for name, info in sorted(result.items()):
        print(f"  {name:30s} count={info['count']:>8d} indexes={len(info['indexes'])}")


if __name__ == "__main__":
    main()
