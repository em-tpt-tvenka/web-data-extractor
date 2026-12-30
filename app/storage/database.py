from __future__ import annotations

import asyncio

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

from app.core.config import settings
from app.core.logging import get_logger

_log = get_logger("database")
_host_logged = False

# One Motor client per live event loop, keyed by the loop object itself (not
# id(loop), which a closed-and-GC'd loop could reuse). Celery runs each task
# in its own asyncio.run() loop, so without evicting closed loops here every
# task would leak a client and its connection pool forever.
_clients: list[tuple[asyncio.AbstractEventLoop, AsyncIOMotorClient]] = []

def _evict_closed_loops() -> None:
    global _clients
    still_open = []
    for loop, client in _clients:
        if loop.is_closed():
            client.close()
        else:
            still_open.append((loop, client))
    _clients = still_open

def get_client() -> AsyncIOMotorClient:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.get_event_loop()
    _evict_closed_loops()
    for existing_loop, client in _clients:
        if existing_loop is loop:
            return client
    kwargs: dict = {"serverSelectionTimeoutMS": settings.mongo_timeout_ms}
    if settings.mongo_uri.startswith("mongodb+srv://"):
        # Atlas (mongodb+srv) needs a CA bundle on Windows Pythons.
        try:
            import certifi

            kwargs["tlsCAFile"] = certifi.where()
        except ImportError:
            pass
    client = AsyncIOMotorClient(settings.mongo_uri, **kwargs)
    _clients.append((loop, client))
    global _host_logged
    if not _host_logged:
        # Host and database only (credentials stripped), so a process pointed at
        # the wrong MongoDB is visible in the API and worker logs.
        _host_logged = True
        host = settings.mongo_uri.split("@")[-1].split("/")[0].split("?")[0]
        _log.info("event=mongo_connect host=%s db=%s", host, settings.mongo_db)
    return client

def get_db() -> AsyncIOMotorDatabase:
    return get_client()[settings.mongo_db]

async def ensure_indexes() -> None:
    if not settings.use_mongodb:
        return
    db = get_db()
    await db.jobs.create_index("job_id", unique=True)
    # Nothing queries jobs by status/platform yet, but a future job-listing
    # or recovery query will, and the index costs nothing at today's scale.
    await db.jobs.create_index([("status", 1), ("platform", 1)])
    await db.jobs.create_index([("created_at", -1)])  # Jobs Monitor: newest first
    await db.records.create_index("tenant.tenant_id")
    await db.records.create_index("source.platform")
    # Data Explorer sorts by last_seen_at; Overview's chart ranges over first_seen_at.
    await db.records.create_index([("lifecycle.last_seen_at", -1)])
    await db.records.create_index("lifecycle.first_seen_at")
    await db.records.create_index("deduplication.content_hash")
    await db.records.create_index("provenance.collection_run_id")
    await db.records.create_index(
        [("tenant.tenant_id", 1), ("source.platform", 1), ("source.source_item_id", 1)]
    )
