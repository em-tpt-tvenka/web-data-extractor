from __future__ import annotations

from app.core.config import settings
from app.core.logging import get_logger

_log = get_logger("cancellation")

_CANCEL_REQUESTED: set[str] = set()
_REDIS_KEY_PREFIX = "job_cancel_requested:"
_REDIS_TTL_SECONDS = 24 * 3600


def _uses_redis() -> bool:
    return settings.job_executor != "inline"


def _new_redis():
    # A new client per call: Celery runs every job in its own event loop, and
    # a cached client stays bound to the first (closed) one.
    import redis.asyncio as redis_asyncio  # optional unless job_executor=celery
    return redis_asyncio.from_url(settings.celery_broker_url)


async def request_cancel(job_id: str) -> None:
    _CANCEL_REQUESTED.add(job_id)
    if not _uses_redis():
        return
    client = _new_redis()
    try:
        await client.set(f"{_REDIS_KEY_PREFIX}{job_id}", "1", ex=_REDIS_TTL_SECONDS)
    except Exception:
        _log.exception("event=cancel_flag_write_failed job_id=%s", job_id)
    finally:
        await client.aclose()


async def is_cancel_requested(job_id: str | None) -> bool:
    if not job_id:
        return False
    if job_id in _CANCEL_REQUESTED:
        return True
    if not _uses_redis():
        return False
    client = _new_redis()
    try:
        return bool(await client.exists(f"{_REDIS_KEY_PREFIX}{job_id}"))
    except Exception:
        # Redis trouble must not stop a job: treat as "not cancelled".
        _log.warning("event=cancel_flag_read_failed job_id=%s", job_id)
        return False
    finally:
        await client.aclose()


async def clear_cancel_request(job_id: str) -> None:
    _CANCEL_REQUESTED.discard(job_id)
    if not _uses_redis():
        return
    client = _new_redis()
    try:
        await client.delete(f"{_REDIS_KEY_PREFIX}{job_id}")
    except Exception:
        _log.warning("event=cancel_flag_clear_failed job_id=%s", job_id)
    finally:
        await client.aclose()


# Synchronous, in-process-only checks kept for existing callers.
def cancel_requested(job_id: str) -> bool:
    return job_id in _CANCEL_REQUESTED


def clear_cancel_requested(job_id: str) -> None:
    _CANCEL_REQUESTED.discard(job_id)
