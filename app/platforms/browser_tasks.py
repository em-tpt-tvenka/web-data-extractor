"""Start a background coroutine that launches a browser from the API process.

On Windows, ``uvicorn --reload`` (and some other hosts) run the server on a
SelectorEventLoop, which cannot start subprocesses: Playwright then fails to
launch Chrome with a bare ``NotImplementedError`` (empty message), so a
"Log in now" click never opens a window. ``JobManager._dispatch_inline``
works around the same limitation for inline jobs; this does the same for the
interactive login flows: on such a loop the coroutine runs on its own
ProactorEventLoop in a daemon thread. Everywhere else it is a plain task on
the running loop.

Mongo access stays safe on the extra loop: ``app.storage.database.get_client``
keeps one Motor client per event loop.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from collections.abc import Callable, Coroutine
from typing import Any

from app.core.logging import get_logger

_log = get_logger("browser_tasks")

# Strong references, so a running task is never garbage-collected mid-flight.
_TASKS: set[asyncio.Task] = set()


def _loop_can_spawn_subprocesses(loop: asyncio.AbstractEventLoop) -> bool:
    if sys.platform != "win32":
        return True
    proactor = getattr(asyncio, "ProactorEventLoop", None)
    return proactor is not None and isinstance(loop, proactor)


def start_browser_task(factory: Callable[[], Coroutine[Any, Any, None]], *, name: str) -> None:
    """Run ``factory()`` in the background on a loop that can launch Chrome.

    ``factory`` must create the coroutine (not be one), because on Windows it
    is called inside the worker thread, on that thread's own loop."""
    loop = asyncio.get_running_loop()
    if _loop_can_spawn_subprocesses(loop):
        task = loop.create_task(factory(), name=name)
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)
        return

    def _thread_main() -> None:
        proactor = asyncio.ProactorEventLoop()  # type: ignore[attr-defined]  # Windows only
        try:
            asyncio.set_event_loop(proactor)
            proactor.run_until_complete(factory())
            # Let work the coroutine started finish too (e.g. an inline-mode
            # job retried after sign-in) instead of destroying it with the loop.
            while pending := [t for t in asyncio.all_tasks(proactor) if not t.done()]:
                proactor.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        except Exception:
            _log.exception("event=browser_task_failed name=%s", name)
        finally:
            proactor.close()

    threading.Thread(target=_thread_main, name=name, daemon=True).start()


def describe_launch_error(exc: BaseException) -> str:
    """Readable text for a browser-launch failure; some (NotImplementedError)
    carry no message at all, which previously showed as an empty reason."""
    text = str(exc).strip()
    if isinstance(exc, NotImplementedError) and not text:
        return ("this server's event loop cannot start Chrome (NotImplementedError); "
                "restart the API, or run it without --reload")
    lowered = text.lower()
    if any(s in lowered for s in ("cdp-ready", "target page, context or browser has been closed",
                                  "user data directory is already in use", "processsingleton")):
        return (f"{text} -- the browser profile is probably open in another Chrome window or "
                f"in a running scrape job; close that window or wait for/stop the job, then try again")
    return text or type(exc).__name__


__all__ = ["start_browser_task", "describe_launch_error"]
