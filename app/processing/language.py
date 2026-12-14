from __future__ import annotations

import os
import sys
from collections import OrderedDict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from langdetect import DetectorFactory, LangDetectException, detect

DetectorFactory.seed = 0  # deterministic, also in pool workers (set on import)

_MIN_CHARS = 3

_NORMALIZE = {"zh-cn": "zh", "zh-tw": "zh"}


# Bounded LRU cache: evicts the least-recently-used entry instead of
# clearing everything once it fills, so frequently-reused text (a common
# short review phrase) isn't re-detected from scratch on every large job.
_CACHE: "OrderedDict[str, str | None]" = OrderedDict()
_CACHE_MAX = 100_000
_POOL: ProcessPoolExecutor | None = None
PARALLEL_THRESHOLD = 300


def _detect_uncached(text: str) -> str | None:
    try:
        code = detect(text)
    except LangDetectException:
        return None
    return _NORMALIZE.get(code, code)


def _remember(text: str, code: str | None) -> None:
    if text in _CACHE:
        _CACHE.move_to_end(text)
        _CACHE[text] = code
        return
    if len(_CACHE) >= _CACHE_MAX:
        _CACHE.popitem(last=False)  # evict the least-recently-used entry only
    _CACHE[text] = code


def detect_language(text: str | None) -> str | None:
    if not text:
        return None
    stripped = text.strip()
    if len(stripped) < _MIN_CHARS:
        return None
    if stripped in _CACHE:
        _CACHE.move_to_end(stripped)  # mark as recently used
        return _CACHE[stripped]
    code = _detect_uncached(stripped)
    _remember(stripped, code)
    return code


def _workers() -> int:
    try:
        from app.core.config import settings
        configured = settings.language_workers
    except Exception:
        configured = None
    if configured is not None:
        return max(0, configured)
    return max(0, min(4, (os.cpu_count() or 1) - 1))


def _pool(workers: int) -> ProcessPoolExecutor:
    global _POOL
    if _POOL is None:
        # Ensure spawned Windows worker processes (e.g. under celery.exe) can import `app`.
        # A spawned child replaces its sys.path with a copy of the parent's, so
        # PYTHONPATH alone is not enough: Celery removes the project folder from
        # sys.path again after loading the app, and the children then fail with
        # "No module named 'app'". Put the project root on sys.path itself.
        root = str(Path(__file__).resolve().parents[2])
        if root not in sys.path:
            sys.path.insert(0, root)
        cur = os.environ.get("PYTHONPATH", "")
        if root not in cur.split(os.pathsep):
            os.environ["PYTHONPATH"] = f"{root}{os.pathsep}{cur}" if cur else root
        _POOL = ProcessPoolExecutor(max_workers=workers)
    return _POOL


def detect_languages(texts: list[str | None]) -> list[str | None]:
    """``detect_language`` for many texts at once (same results). Batches of
    at least ``PARALLEL_THRESHOLD`` new texts run in a reused process pool;
    smaller ones, or any pool failure, fall back to in-process detection."""
    todo = []
    seen: set[str] = set()
    for t in texts:
        s = (t or "").strip()
        if len(s) >= _MIN_CHARS and s not in _CACHE and s not in seen:
            seen.add(s)
            todo.append(s)
    workers = _workers()
    if len(todo) >= PARALLEL_THRESHOLD and workers > 1:
        try:
            chunk = max(16, len(todo) // (workers * 4))
            for s, code in zip(todo, _pool(workers).map(_detect_uncached, todo, chunksize=chunk)):
                _remember(s, code)
        except Exception:
            # A broken pool stays broken: drop it so the next batch starts a
            # fresh one, and finish this batch in-process below.
            global _POOL
            if _POOL is not None:
                _POOL.shutdown(wait=False, cancel_futures=True)
                _POOL = None
    return [detect_language(t) for t in texts]
