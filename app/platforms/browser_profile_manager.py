"""Centralized owner of persistent Chrome browser profiles.

One persistent ``--user-data-dir`` can only ever be opened by a single live
Chrome process at a time -- Chrome's own singleton-instance behaviour: a
second concurrent launch against the same profile is not rejected cleanly,
it is silently forwarded to the first instance and the second process exits
right away. Playwright surfaces that as a generic ``TargetClosedError``
("Target page, context or browser has been closed", often with exit code
21) that looks like a random browser bug rather than what it actually is.

Every platform here reuses one persistent profile per site across many
separate launches: a scrape job's own run, an interactive login/verification
window opened from the API process (``app.platforms.*.login_flow``), and
(Amazon) five marketplace domains sharing one profile. Before this module,
each of those launch paths guarded against collisions independently and
incompletely -- e.g. a one-time ``pids_holding_profile()`` process scan,
taken once before the launch rather than atomically with it, leaving a race
window the launch itself could still lose if another launch started in the
gap.

This module is the single place that owns the acquire/release decision for
a given profile directory. It reuses the exact dual-backend primitive
already proven in ``app.orchestrator.platform_locks``: an in-process
``threading.Lock`` when ``settings.job_executor == "inline"`` (everything
runs in one OS process), a Redis-backed distributed lock otherwise (Celery
worker processes and the API process -- where every login_flow/verify
window runs -- are separate OS processes that cannot see each other's
in-memory locks). The lock key is the resolved profile *directory*, not a
platform name, so it is correct by construction for Amazon's one-profile/
five-marketplaces case and independent across platforms.

Two ways to use it:

* ``held(profile_dir, owner=..., blocking=...)`` -- an ``async with`` block
  for a caller whose own lock lifetime matches one function body (every
  ``login_flow.py`` interactive window: acquire, drive the browser, release
  when the function returns).
* ``acquire_blocking`` / ``try_acquire`` / ``release`` directly -- for a
  caller whose browser context must outlive the function that launched it
  (every platform engine's own job launch, via
  ``app.platforms.browser_launch.with_chrome_fallback``, which patches
  ``ctx.close`` to release the lock when the browser context eventually
  closes).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import threading
import time
import uuid
from pathlib import Path

from app.core.config import settings
from app.core.logging import get_logger

_log = get_logger("browser_profile_manager")

_POLL_INTERVAL_SECONDS = 1.0
# Matches app.orchestrator.platform_locks' job-level Redis lock TTL: a safety
# net against a process that dies holding the lock (crash, kill -9, power
# loss) rather than the normal release path -- not a soft timeout for
# ordinary use, which is bounded by each caller's own browser session length.
_LOCK_TTL_SECONDS = 4 * 3600

_HOSTNAME = socket.gethostname()


class ProfileBusyError(Exception):
    """Raised by a non-blocking acquire when another owner already holds the
    profile. ``.holder`` is a best-effort, human-readable description of who
    holds it (the other acquirer's own ``owner`` string) for a clear
    user-facing message instead of a raw Playwright launch failure."""

    def __init__(self, profile_dir: str, holder: str | None):
        self.profile_dir = profile_dir
        self.holder = holder
        detail = f" by {holder}" if holder else ""
        super().__init__(
            f"browser profile {profile_dir!r} is already in use{detail} -- close that window "
            "or wait for/stop the job using it, then try again"
        )


def _key(profile_dir: str) -> str:
    return str(Path(profile_dir).resolve())


def _inline_mode() -> bool:
    return settings.job_executor == "inline"


# ── in-process backend (job_executor == "inline": a single OS process) ────

_inline_dict_lock = threading.Lock()
_inline_locks: dict[str, threading.Lock] = {}
_inline_owners: dict[str, dict] = {}  # key -> {token, owner, pid, acquired_at}


def _inline_lock(key: str) -> threading.Lock:
    with _inline_dict_lock:
        lock = _inline_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _inline_locks[key] = lock
        return lock


async def _inline_try_acquire(key: str, owner: str) -> str | None:
    got = await asyncio.to_thread(_inline_lock(key).acquire, False)
    if not got:
        return None
    token = uuid.uuid4().hex
    _inline_owners[key] = {"token": token, "owner": owner, "pid": os.getpid(), "acquired_at": time.time()}
    return token


async def _inline_acquire_blocking(key: str, owner: str, wait_timeout: float | None) -> str:
    lock = _inline_lock(key)
    if wait_timeout is None:
        await asyncio.to_thread(lock.acquire)
    else:
        got = await asyncio.to_thread(lock.acquire, True, wait_timeout)
        if not got:
            raise TimeoutError(f"timed out waiting {wait_timeout:g}s for browser profile lock {key!r}")
    token = uuid.uuid4().hex
    _inline_owners[key] = {"token": token, "owner": owner, "pid": os.getpid(), "acquired_at": time.time()}
    return token


def _inline_release(key: str, token: str) -> None:
    current = _inline_owners.get(key)
    if current is None or current.get("token") != token:
        # Never release a lock this caller doesn't actually own -- either
        # already released (finally-block double release, harmless no-op)
        # or, if it ever happened, another owner's lock (must not touch it).
        _log.warning("event=profile_lock_release_mismatch key=%s", key)
        return
    _inline_owners.pop(key, None)
    _inline_lock(key).release()


def _inline_owner(key: str) -> str | None:
    info = _inline_owners.get(key)
    return info.get("owner") if info else None


# ── cross-process backend (job_executor != "inline": Redis) ───────────────

# One Redis client per live event loop -- Celery runs each task in its own
# asyncio.run() loop, so a single cached client would have its connections
# bound to whichever task's loop created it first (see
# app.orchestrator.platform_locks._get_redis, mirrored here).
_redis_clients: list[tuple[asyncio.AbstractEventLoop, object]] = []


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


_RELEASE_IF_OWNER_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


def _redis_key(key: str) -> str:
    return f"browser_profile_lock:{key}"


def _redis_meta_key(key: str) -> str:
    return f"browser_profile_lock_meta:{key}"


async def _redis_try_acquire(key: str, owner: str) -> str | None:
    client = _get_redis()
    token = uuid.uuid4().hex
    acquired = await client.set(_redis_key(key), token, nx=True, ex=_LOCK_TTL_SECONDS)
    if not acquired:
        return None
    # Best-effort only: a clear "who holds it" message for ProfileBusyError.
    # Correctness (mutual exclusion) never depends on this key -- only on
    # the NX-guarded lock key above.
    try:
        meta = json.dumps({"owner": owner, "pid": os.getpid(), "host": _HOSTNAME, "acquired_at": time.time()})
        await client.set(_redis_meta_key(key), meta, ex=_LOCK_TTL_SECONDS)
    except Exception:
        pass
    return token


async def _redis_acquire_blocking(key: str, owner: str, wait_timeout: float | None) -> str:
    deadline = None if wait_timeout is None else time.monotonic() + wait_timeout
    logged_wait = False
    while True:
        token = await _redis_try_acquire(key, owner)
        if token is not None:
            return token
        if not logged_wait:
            _log.info("event=profile_lock_wait key=%s owner=%s backend=redis", key, owner)
            logged_wait = True
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError(f"timed out waiting {wait_timeout:g}s for browser profile lock {key!r}")
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)


async def _redis_release(key: str, token: str) -> None:
    client = _get_redis()
    try:
        released = await client.eval(_RELEASE_IF_OWNER_SCRIPT, 1, _redis_key(key), token)
        if not released:
            _log.warning("event=profile_lock_release_mismatch key=%s backend=redis", key)
    except Exception:
        _log.exception("event=profile_lock_release_failed key=%s backend=redis", key)
    try:
        await client.delete(_redis_meta_key(key))
    except Exception:
        pass


async def _redis_owner(key: str) -> str | None:
    client = _get_redis()
    try:
        raw = await client.get(_redis_meta_key(key))
    except Exception:
        return None
    if not raw:
        return None
    try:
        return json.loads(raw).get("owner")
    except Exception:
        return None


# ── public API ──────────────────────────────────────────────────────────

async def try_acquire(profile_dir: str, *, owner: str) -> str | None:
    """Non-blocking. Returns an opaque ownership token if acquired, else
    None (another owner currently holds this profile)."""
    key = _key(profile_dir)
    token = (await _inline_try_acquire(key, owner) if _inline_mode()
             else await _redis_try_acquire(key, owner))
    if token:
        _log.info("event=profile_lock_acquired profile=%s owner=%s blocking=False", key, owner)
    return token


async def acquire_blocking(profile_dir: str, *, owner: str, wait_timeout: float | None = None) -> str:
    """Waits (polling) until the profile is free, or raises TimeoutError
    after ``wait_timeout`` seconds (None = wait indefinitely)."""
    key = _key(profile_dir)
    token = (await _inline_acquire_blocking(key, owner, wait_timeout) if _inline_mode()
             else await _redis_acquire_blocking(key, owner, wait_timeout))
    _log.info("event=profile_lock_acquired profile=%s owner=%s blocking=True", key, owner)
    return token


async def release(profile_dir: str, token: str) -> None:
    """Release ``profile_dir``, only if ``token`` matches its current holder
    -- one process/caller can never release another's lock."""
    key = _key(profile_dir)
    if _inline_mode():
        _inline_release(key, token)
    else:
        await _redis_release(key, token)
    _log.info("event=profile_lock_released profile=%s", key)


async def current_owner(profile_dir: str) -> str | None:
    """Best-effort: the ``owner`` string of whoever currently holds this
    profile, for a clear busy message. None if free or unknown."""
    key = _key(profile_dir)
    return _inline_owner(key) if _inline_mode() else await _redis_owner(key)


@contextlib.asynccontextmanager
async def held(profile_dir: str | None, *, owner: str, blocking: bool = True,
                wait_timeout: float | None = None):
    """``async with`` sugar for a caller whose own lock lifetime matches one
    function body. Raises :class:`ProfileBusyError` immediately when
    ``blocking=False`` and another owner already holds the profile -- the
    shape every interactive login/verification window wants (tell the human
    right away instead of a launch failing confusingly, or a silent
    indefinite wait with no explanation).

    A no-op (profile unlocked, nothing acquired) when ``profile_dir`` is
    falsy: no persistent profile means no shared resource to serialize."""
    if not profile_dir:
        yield
        return
    if blocking:
        token = await acquire_blocking(profile_dir, owner=owner, wait_timeout=wait_timeout)
    else:
        token = await try_acquire(profile_dir, owner=owner)
        if token is None:
            holder = await current_owner(profile_dir)
            raise ProfileBusyError(profile_dir, holder)
    try:
        yield
    finally:
        await release(profile_dir, token)
