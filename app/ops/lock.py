"""Mutual exclusion for backup/restore, mirroring platform_locks's Redis
SET-NX-EX + Lua idiom. Redis-backed (not Mongo-backed) so it still works
while Mongo itself is down or mid-restore.
"""

from __future__ import annotations

import contextlib
import uuid

from app.core.logging import get_logger

_log = get_logger("ops.lock")

_LOCK_KEY = "mongo_ops_lock"
_LOCK_TTL_SECONDS = 2 * 3600

_RELEASE_IF_OWNER_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

_redis_client = None

def _get_redis():
    global _redis_client
    if _redis_client is None:
        import redis.asyncio as redis_asyncio
        from app.core.config import settings
        _redis_client = redis_asyncio.from_url(settings.celery_broker_url)
    return _redis_client


class OpsLockHeldError(RuntimeError):
    """Raised when a backup/restore is attempted while another is already running."""


@contextlib.asynccontextmanager
async def ops_lock():
    client = _get_redis()
    token = uuid.uuid4().hex
    acquired = await client.set(_LOCK_KEY, token, nx=True, ex=_LOCK_TTL_SECONDS)
    if not acquired:
        _log.warning("event=ops_lock_busy key=%s", _LOCK_KEY)
        raise OpsLockHeldError("a backup or restore is already in progress")
    try:
        yield
    finally:
        try:
            await client.eval(_RELEASE_IF_OWNER_SCRIPT, 1, _LOCK_KEY, token)
        except Exception:
            _log.exception("event=ops_lock_release_failed key=%s", _LOCK_KEY)
