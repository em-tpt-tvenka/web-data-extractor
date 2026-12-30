"""Serve a job's own export files (download + preview) to the UI.

Only paths recorded in the job's ``exports`` field are ever served, and they
must resolve inside ``settings.export_dir`` -- no client-supplied paths. A
path written by a Docker worker (``/app/local_data/exports/...``) is mapped
onto this process's export_dir, so files exported in a container can be
downloaded from an API running natively (and vice versa).
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from app.core.config import settings
from app.core.exceptions import JobNotFoundError

PREVIEW_MAX_BYTES = 25 * 1024 * 1024
PREVIEW_DEFAULT_ROWS = 50
PREVIEW_MAX_ROWS = 500


def export_entries(exports: Any) -> dict[str, str]:
    """Job ``exports`` value -> {key: stored path}. Usually {"json": ..., "excel": ...}."""
    out: dict[str, str] = {}
    if isinstance(exports, dict):
        items = exports.items()
    elif isinstance(exports, list):
        items = ((str(i), v) for i, v in enumerate(exports))
    else:
        return out
    for key, value in items:
        if isinstance(value, str) and value:
            out[str(key)] = value
        elif isinstance(value, list):
            for i, v in enumerate(value):
                if isinstance(v, str) and v:
                    out[f"{key}-{i}"] = v
    return out


def resolve_export(stored: str) -> Path | None:
    """Local, existing file for a stored export path, confined to export_dir."""
    root = Path(settings.export_dir).resolve()
    candidates = [Path(stored)]
    parts = PurePosixPath(stored.replace("\\", "/")).parts
    if "exports" in parts:
        idx = len(parts) - 1 - parts[::-1].index("exports")
        rel = parts[idx + 1:]
        if rel:
            candidates.append(root.joinpath(*rel))
    for c in candidates:
        try:
            p = c.resolve()
        except OSError:
            continue
        if p.is_file() and p.is_relative_to(root):
            return p
    return None


def find_export(job_doc: dict | None, job_id: str, key: str) -> Path:
    if job_doc is None:
        raise JobNotFoundError(f"job '{job_id}' not found")
    stored = export_entries(job_doc.get("exports")).get(key)
    if stored is None:
        raise JobNotFoundError(f"job '{job_id}' has no '{key}' export")
    path = resolve_export(stored)
    if path is None:
        raise JobNotFoundError(f"export file for '{key}' is no longer on disk")
    return path


def _cell(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return str(v)


def preview(path: Path, rows: int = PREVIEW_DEFAULT_ROWS) -> dict:
    rows = max(1, min(rows, PREVIEW_MAX_ROWS))
    base = {"file_name": path.name, "size_bytes": path.stat().st_size}
    suffix = path.suffix.lower()

    if suffix == ".json":
        if base["size_bytes"] > PREVIEW_MAX_BYTES:
            return {**base, "type": "unsupported", "reason": "file too large to preview; download it instead"}
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {**base, "type": "json", "total": len(data), "items": data[:rows]}
        return {**base, "type": "json", "total": 1, "items": [data]}

    if suffix in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook  # noqa: PLC0415

        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            sheets = []
            for ws in wb.worksheets:
                it = ws.iter_rows(values_only=True)
                header = next(it, None)
                columns = [str(c) if c is not None else "" for c in (header or [])]
                body = []
                for r in it:
                    if len(body) >= rows:
                        break
                    body.append([_cell(v) for v in r])
                total = max((ws.max_row or 1) - 1, len(body))
                sheets.append({"name": ws.title, "columns": columns, "rows": body, "total": total})
        finally:
            wb.close()
        return {**base, "type": "table", "sheets": sheets}

    if suffix in (".csv", ".txt"):
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return {**base, "type": "text", "total": len(lines), "lines": lines[: rows + 1]}

    return {**base, "type": "unsupported", "reason": f"no preview for {suffix or 'this'} files"}
