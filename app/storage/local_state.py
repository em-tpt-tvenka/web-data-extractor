"""File-backed replacements for the small MongoDB state the scrape path needs
when ``settings.use_mongodb`` is False: job documents (read by the API and the
Celery worker, so they must live on disk, not in memory) and the default
tenant/project context. Scraped data itself goes to the JSON/Excel exports.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.config import settings

_lock = threading.Lock()


def _jobs_dir() -> Path:
    d = Path(settings.jobs_dir)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _job_path(job_id: str) -> Path:
    return _jobs_dir() / f"{re.sub(r'[^A-Za-z0-9._-]', '_', job_id)}.json"


def _default(value: Any):
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError:
        return None


def write_json(path: Path, doc: dict) -> None:
    """Atomic write (temp file + replace) so a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=2, default=_default)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def job_get(job_id: str) -> dict | None:
    return read_json(_job_path(job_id))


def job_put(doc: dict) -> None:
    with _lock:
        write_json(_job_path(doc["job_id"]), doc)


def job_update(job_id: str, fields: dict) -> None:
    with _lock:
        path = _job_path(job_id)
        doc = read_json(path)
        if doc is None:
            return
        doc.update(fields)
        write_json(path, doc)


def provisioning_context(factory) -> dict:
    """The default tenant/project ids, created once and reused."""
    path = _jobs_dir().parent / "provisioning.json"
    with _lock:
        doc = read_json(path)
        if doc and doc.get("tenant_id") and doc.get("project_id"):
            return doc
        doc = factory()
        write_json(path, doc)
        return doc
