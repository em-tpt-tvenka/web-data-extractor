"""Manually trigger a MongoDB backup, bypassing Celery.

Usage::

    python -m app.tools.run_backup
"""

from __future__ import annotations

import asyncio
import json

from app.ops.backup import run_backup


def main() -> None:
    result = asyncio.run(run_backup("manual"))
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result.get("status") == "success" else 1)


if __name__ == "__main__":
    main()
