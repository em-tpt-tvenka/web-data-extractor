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
from datetime import datetime, timezone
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


def job_update_if_version(job_id: str, expected_version: int, fields: dict) -> bool:
    """Local-file counterpart of JobRepository.mark_status_if_current_version
    -- the file lock already serializes this, so "current version" just means
    "unchanged since the caller read it"."""
    with _lock:
        path = _job_path(job_id)
        doc = read_json(path)
        if doc is None or doc.get("execution_version") != expected_version:
            return False
        doc.update(fields)
        write_json(path, doc)
        return True


def _parse_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        ts = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts


def job_try_claim(job_id: str, run_token: str, stale_cutoff: datetime) -> bool:
    """Local-file counterpart of JobRepository.try_claim_run -- same
    staleness rule (a claim whose own liveness signal is older than
    stale_cutoff can be stolen by a fresh attempt)."""
    with _lock:
        path = _job_path(job_id)
        doc = read_json(path)
        if doc is None:
            return False
        current = doc.get("running_token")
        if current:
            alive_ts = _parse_timestamp(doc.get("last_heartbeat_at") or doc.get("started_at"))
            if alive_ts is not None and alive_ts >= stale_cutoff:
                return False
        doc["running_token"] = run_token
        write_json(path, doc)
        return True


def job_release_claim(job_id: str, run_token: str) -> None:
    """Local-file counterpart of JobRepository.release_run -- only clears the
    claim if it still belongs to run_token."""
    with _lock:
        path = _job_path(job_id)
        doc = read_json(path)
        if doc is None or doc.get("running_token") != run_token:
            return
        doc["running_token"] = None
        write_json(path, doc)


def job_list(*, statuses: set[str] | None = None) -> list[dict]:
    out = []
    for path in _jobs_dir().glob("*.json"):
        doc = read_json(path)
        if doc is None:
            continue
        if statuses is not None and doc.get("status") not in statuses:
            continue
        out.append(doc)
    return out


def _captcha_dir() -> Path:
    d = Path(settings.jobs_dir).parent / "captcha_challenges"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _captcha_path(challenge_id: str) -> Path:
    return _captcha_dir() / f"{re.sub(r'[^A-Za-z0-9._-]', '_', challenge_id)}.json"


def captcha_get(challenge_id: str) -> dict | None:
    return read_json(_captcha_path(challenge_id))


def captcha_put(doc: dict) -> None:
    with _lock:
        write_json(_captcha_path(doc["challenge_id"]), doc)


def captcha_update(challenge_id: str, fields: dict) -> None:
    with _lock:
        path = _captcha_path(challenge_id)
        doc = read_json(path)
        if doc is None:
            return
        doc.update(fields)
        write_json(path, doc)


def captcha_list(*, job_id: str | None = None, states: set[str] | None = None) -> list[dict]:
    out = []
    for path in _captcha_dir().glob("*.json"):
        doc = read_json(path)
        if doc is None:
            continue
        if job_id is not None and doc.get("job_id") != job_id:
            continue
        if states is not None and doc.get("state") not in states:
            continue
        out.append(doc)
    return out


def _anomaly_dir() -> Path:
    d = Path(settings.jobs_dir).parent / "anomaly_events"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _anomaly_path(event_id: str) -> Path:
    return _anomaly_dir() / f"{re.sub(r'[^A-Za-z0-9._-]', '_', event_id)}.json"


def anomaly_put(doc: dict) -> None:
    with _lock:
        write_json(_anomaly_path(doc["event_id"]), doc)


def anomaly_update(event_id: str, fields: dict) -> None:
    with _lock:
        path = _anomaly_path(event_id)
        doc = read_json(path)
        if doc is None:
            return
        doc.update(fields)
        write_json(path, doc)


def anomaly_list(*, platform: str | None = None, status: str | None = None) -> list[dict]:
    out = []
    for path in _anomaly_dir().glob("*.json"):
        doc = read_json(path)
        if doc is None:
            continue
        if platform is not None and doc.get("platform") != platform:
            continue
        if status is not None and doc.get("status") != status:
            continue
        out.append(doc)
    return out


def _intervention_event_dir() -> Path:
    d = Path(settings.jobs_dir).parent / "intervention_events"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _intervention_event_path(event_id: str) -> Path:
    return _intervention_event_dir() / f"{re.sub(r'[^A-Za-z0-9._-]', '_', event_id)}.json"


def intervention_event_put(doc: dict) -> None:
    with _lock:
        write_json(_intervention_event_path(doc["event_id"]), doc)


def intervention_event_list(*, job_id: str | None = None,
                            challenge_id: str | None = None) -> list[dict]:
    out = []
    for path in _intervention_event_dir().glob("*.json"):
        doc = read_json(path)
        if doc is None:
            continue
        if job_id is not None and doc.get("job_id") != job_id:
            continue
        if challenge_id is not None and doc.get("challenge_id") != challenge_id:
            continue
        out.append(doc)
    return out


def _baseline_path(platform: str) -> Path:
    d = Path(settings.jobs_dir).parent / "platform_baselines"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{re.sub(r'[^A-Za-z0-9._-]', '_', platform)}.json"


def baseline_get(platform: str) -> dict | None:
    return read_json(_baseline_path(platform))


def baseline_put(platform: str, doc: dict) -> None:
    with _lock:
        write_json(_baseline_path(platform), doc)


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
