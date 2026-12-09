from __future__ import annotations

import asyncio

from app.core.config import settings
from app.ops import MONGO_CONTAINER

DOCKER_EXEC_TIMEOUT = 1800.0  # 30 min -- generous for today's data volume


def internal_root_uri() -> str:
    """Root URI at localhost:27017 (the in-container port); root is needed
    since the app user can't create/drop the scratch verification db."""
    return (
        f"mongodb://{settings.mongo_root_username}:{settings.mongo_root_password}"
        "@localhost:27017/?authSource=admin"
    )


async def docker_exec(*args: str, timeout: float = DOCKER_EXEC_TIMEOUT) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "docker", "exec", MONGO_CONTAINER, *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    return proc.returncode or 0, stdout.decode(errors="replace"), stderr.decode(errors="replace")
