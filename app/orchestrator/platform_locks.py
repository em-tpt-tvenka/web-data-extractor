from __future__ import annotations

import asyncio
import contextlib
import uuid

from app.core.config import settings
from app.core.logging import get_logger

_log = get_logger("platform_locks")

_inline_locks: dict[str, asyncio.Lock] = {}

def _inline_lock(platform: str) -> asyncio.Lock:
    lock = _inline_locks.get(platform)
    if lock is None:
        lock = asyncio.Lock()
        _inline_locks[platform] = lock
    return lock

_redis_client = None

def _get_redis():
    global _redis_client
    if _redis_client is None:
        import redis.asyncio as redis_asyncio  # local import: optional unless job_executor=celery
        _redis_client = redis_asyncio.from_url(settings.celery_broker_url)
    return _redis_client

_REDIS_LOCK_TTL_SECONDS = 4 * 3600
_REDIS_POLL_INTERVAL_SECONDS = 2.0

_RELEASE_IF_OWNER_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


@contextlib.asynccontextmanager
async def _redis_lock(platform: str):
    client = _get_redis()
    key = f"platform_lock:{platform}"
    token = uuid.uuid4().hex
    waited = False
    while True:
        acquired = await client.set(key, token, nx=True, ex=_REDIS_LOCK_TTL_SECONDS)
        if acquired:
            break
        waited = True
        _log.info("event=platform_lock_wait platform=%s backend=redis", platform)
        await asyncio.sleep(_REDIS_POLL_INTERVAL_SECONDS)
    if waited:
        _log.info("event=platform_lock_acquired platform=%s backend=redis", platform)
    try:
        yield
    finally:
        try:
            await client.eval(_RELEASE_IF_OWNER_SCRIPT, 1, key, token)
        except Exception:
            _log.exception("event=platform_lock_release_failed platform=%s backend=redis", platform)


@contextlib.asynccontextmanager
async def platform_lock(platform: str):
    if settings.job_executor == "inline":
        lock = _inline_lock(platform)
        if lock.locked():
            _log.info("event=platform_lock_wait platform=%s backend=inline", platform)
        async with lock:
            yield
        return
    async with _redis_lock(platform):
        yield
