"""Mutual exclusion for backup/restore, mirroring platform_locks's Redis
SET-NX-EX + Lua idiom. Redis-backed (not Mongo-backed) so it still works
while Mongo itself is down or mid-restore.
"""

from __future__ import annotations

import asyncio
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

# One redis client per live event loop -- app.ops.tasks runs each scheduled
# job in its own asyncio.run() loop, so a single cached client would have
# its connections bound to whichever task's loop created it first, and the
# next task's loop would hit "Event loop is closed" (same fix as
# app.orchestrator.platform_locks / app.storage.database).
_redis_clients: list[tuple[asyncio.AbstractEventLoop, "redis_asyncio.Redis"]] = []

def _get_redis():
    import redis.asyncio as redis_asyncio
    from app.core.config import settings
    global _redis_clients
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.get_event_loop()
    _redis_clients = [(l, c) for l, c in _redis_clients if not l.is_closed()]
    for existing_loop, client in _redis_clients:
        if existing_loop is loop:
            return client
    client = redis_asyncio.from_url(settings.celery_broker_url)
    _redis_clients.append((loop, client))
    return client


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
