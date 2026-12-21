from __future__ import annotations

import asyncio
import contextlib
import threading
import uuid

from app.core.config import settings
from app.core.logging import get_logger

_log = get_logger("platform_locks")

# A plain threading.Lock, not asyncio.Lock: JobManager._dispatch_inline runs
# each job on Windows in its own OS thread with its own fresh
# ProactorEventLoop. An asyncio.Lock binds to whichever event loop first
# awaits it (CPython's _LoopBoundMixin) and raises "bound to a different
# event loop" -- or otherwise fails to serialize -- the moment a second,
# concurrent same-platform job (a different thread/loop) tries to acquire
# it. threading.Lock has no loop affinity, so it correctly serializes both
# dispatch shapes: non-Windows inline (many asyncio.create_task on one
# shared loop/thread) and Windows inline (one dedicated thread+loop per
# job). acquire() is awaited via asyncio.to_thread so only that one job's
# own thread blocks while waiting -- never the event loop it's running on.
_inline_dict_lock = threading.Lock()
_inline_locks: dict[str, threading.Lock] = {}

def _inline_lock(platform: str) -> threading.Lock:
    with _inline_dict_lock:
        lock = _inline_locks.get(platform)
        if lock is None:
            lock = threading.Lock()
            _inline_locks[platform] = lock
        return lock

# One redis client per live event loop, same rationale as
# app.storage.database.get_client(): Celery runs each task in its own
# asyncio.run() loop, so a single cached client would have its connections
# bound to whichever task's loop created it first -- the next task's loop
# then hits "Event loop is closed" the moment it's used.
_redis_clients: list[tuple[asyncio.AbstractEventLoop, "redis_asyncio.Redis"]] = []

def _get_redis():
    import redis.asyncio as redis_asyncio  # local import: optional unless job_executor=celery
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

_REDIS_LOCK_TTL_SECONDS = 4 * 3600
_REDIS_POLL_INTERVAL_SECONDS = 2.0

_RELEASE_IF_OWNER_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

# The current owning token per platform, so temporarily_release() can give up
# and reacquire a *new* token while the outer platform_lock()'s own eventual
# release still releases-if-owner correctly (it reads the latest token here
# rather than a value closed over at the original acquire time). Safe because
# only one job ever holds a given platform's lock at a time, by design.
_redis_lock_tokens: dict[str, str] = {}


async def _redis_acquire(client, key: str) -> str:
    token = uuid.uuid4().hex
    while True:
        acquired = await client.set(key, token, nx=True, ex=_REDIS_LOCK_TTL_SECONDS)
        if acquired:
            return token
        await asyncio.sleep(_REDIS_POLL_INTERVAL_SECONDS)


@contextlib.asynccontextmanager
async def _redis_lock(platform: str):
    client = _get_redis()
    key = f"platform_lock:{platform}"
    had_to_wait = (await client.get(key)) is not None
    if had_to_wait:
        _log.info("event=platform_lock_wait platform=%s backend=redis", platform)
    token = await _redis_acquire(client, key)
    _redis_lock_tokens[platform] = token
    if had_to_wait:
        _log.info("event=platform_lock_acquired platform=%s backend=redis", platform)
    try:
        yield
    finally:
        current = _redis_lock_tokens.pop(platform, None)
        if current is not None:
            try:
                await client.eval(_RELEASE_IF_OWNER_SCRIPT, 1, key, current)
            except Exception:
                _log.exception("event=platform_lock_release_failed platform=%s backend=redis", platform)


@contextlib.asynccontextmanager
async def temporarily_release(platform: str):
    """Release the platform lock already held by the caller (usable only from
    inside an already-held ``platform_lock()`` block) for the duration of a
    long human-verification wait, then reacquire it before scraping
    continues. Lets other jobs on the same platform run during the wait
    instead of being blocked for its whole duration. Supported by both the
    inline ``threading.Lock`` and the Redis distributed lock (both support
    release + reacquire). Gated by ``settings.captcha_lock_release_during_wait``
    -- off, this is a no-op (today's "block everything during the wait" behaviour)."""
    if not settings.captcha_lock_release_during_wait:
        yield
        return
    if settings.job_executor == "inline":
        lock = _inline_lock(platform)
        lock.release()
        _log.info("event=platform_lock_temporarily_released platform=%s backend=inline", platform)
        try:
            yield
        finally:
            await asyncio.to_thread(lock.acquire)
            _log.info("event=platform_lock_reacquired platform=%s backend=inline", platform)
        return

    client = _get_redis()
    key = f"platform_lock:{platform}"
    current = _redis_lock_tokens.pop(platform, None)
    if current is not None:
        try:
            await client.eval(_RELEASE_IF_OWNER_SCRIPT, 1, key, current)
        except Exception:
            _log.exception("event=platform_lock_release_failed platform=%s backend=redis", platform)
    _log.info("event=platform_lock_temporarily_released platform=%s backend=redis", platform)
    try:
        yield
    finally:
        new_token = await _redis_acquire(client, key)
        _redis_lock_tokens[platform] = new_token
        _log.info("event=platform_lock_reacquired platform=%s backend=redis", platform)


@contextlib.asynccontextmanager
async def platform_lock(platform: str):
    if settings.job_executor == "inline":
        lock = _inline_lock(platform)
        if lock.locked():
            _log.info("event=platform_lock_wait platform=%s backend=inline", platform)
        await asyncio.to_thread(lock.acquire)
        try:
            yield
        finally:
            lock.release()
        return
    async with _redis_lock(platform):
        yield
