"""Restore a MongoDB backup archive. Defaults to a scratch db unless
--overwrite-live --confirm is given (which also runs a safety backup first).

Usage::

    python -m app.tools.run_restore database_backup_2026-12-08_02-00-00.archive.gz
    python -m app.tools.run_restore <archive> --collection reviews
    python -m app.tools.run_restore <archive> --overwrite-live --confirm
"""

from __future__ import annotations

import argparse
import asyncio
import json

from app.ops.restore import run_restore


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive_filename", help="filename under settings.backup_dir")
    parser.add_argument("--target-db", default=None)
    parser.add_argument("--collection", default=None)
    parser.add_argument("--overwrite-live", action="store_true")
    parser.add_argument("--confirm", action="store_true")
    args = parser.parse_args()

    result = asyncio.run(run_restore(
        args.archive_filename, target_db=args.target_db, collection=args.collection,
        overwrite_live=args.overwrite_live, confirm=args.confirm,
    ))
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result.get("status") == "success" else 1)


if __name__ == "__main__":
    main()
