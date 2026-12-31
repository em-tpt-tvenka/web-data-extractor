"""Chromium browser launch with an automatic fallback to a directly-spawned
Google Chrome process.

Every platform engine launches its browser through Playwright's own Chromium
launcher (``pw.chromium.launch_persistent_context`` / ``pw.chromium.launch``),
using the ``chrome`` channel so it already drives the user's installed Google
Chrome rather than Playwright's bundled Chromium. That remains the preferred,
default path and is completely unchanged by this module.

Some environments block or break Playwright's own launch mechanism itself
(sandbox/policy restrictions, a missing/corrupted Playwright browser install,
a locked-down shell that refuses the exact command line Playwright builds,
etc.) while the browser is otherwise perfectly installed and usable. For
exactly that situation, :func:`with_chrome_fallback` wraps a platform's normal
launch attempt and, only if it raises, falls back to starting the OS-installed
Chrome binary directly via ``subprocess`` (bypassing Playwright's launcher
entirely) and then attaches Playwright to that running process over the
Chrome DevTools Protocol (CDP). From that point on the returned browser
context is an ordinary Playwright ``BrowserContext`` and every existing
scraping code path (parsing, review collection, etc.) works unchanged.
"""

from __future__ import annotations

import asyncio
import os
import platform as _platform
import re
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from app.core.logging import get_logger
from app.platforms import browser_profile_manager

_log = get_logger("browser_launch")

# Matches the userinfo part of a URL (scheme://user:pass@host) so proxy
# credentials embedded in a Playwright/Chromium error message never reach
# logs verbatim -- defense in depth, no active leak confirmed as of writing.
_CREDENTIALS_RE = re.compile(r"://[^/\s@]+:[^/\s@]+@")


def redact_credentials(text: str) -> str:
    """Strip ``user:pass@`` segments from ``text`` before it is logged."""
    return _CREDENTIALS_RE.sub("://***:***@", str(text))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def find_chrome_executable() -> str | None:
    """Locate the installed Google Chrome / Chromium binary on this machine.

    Checked in order: an explicit ``CHROME_PATH`` env var, a PATH lookup, then
    common per-OS install locations (including the Windows registry App Paths
    entry) -- so this also finds Chrome on systems where it is installed but
    not reachable by name from a shell (not "launchable through the command
    line" in the way Playwright's own launcher expects)."""
    env = os.environ.get("CHROME_PATH")
    if env and Path(env).is_file():
        return env

    for name in ("google-chrome-stable", "google-chrome", "chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found

    system = _platform.system()
    candidates: list[str] = []
    if system == "Windows":
        for root in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"),
                     os.environ.get("LOCALAPPDATA")):
            if root:
                candidates.append(str(Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"))
        try:
            import winreg  # noqa: PLC0415 -- Windows-only
            key_path = r"Software\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(hive, key_path) as k:
                        val, _ = winreg.QueryValueEx(k, "")
                        if val:
                            candidates.append(val)
                except OSError:
                    continue
        except ImportError:
            pass
    elif system == "Darwin":
        candidates += [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ]
    else:  # Linux and other Unix-likes
        candidates += [
            "/usr/bin/google-chrome-stable", "/usr/bin/google-chrome",
            "/usr/bin/chromium-browser", "/usr/bin/chromium", "/snap/bin/chromium",
        ]

    for c in candidates:
        if c and Path(c).is_file():
            return c
    return None


async def _wait_cdp_ready(port: int, timeout: float = 20.0) -> None:
    import httpx  # noqa: PLC0415 -- optional/lazy, only needed on this fallback path

    deadline = asyncio.get_event_loop().time() + timeout
    last_exc: Exception | None = None
    async with httpx.AsyncClient(timeout=1.5) as client:
        while asyncio.get_event_loop().time() < deadline:
            try:
                resp = await client.get(f"http://127.0.0.1:{port}/json/version")
                if resp.status_code == 200:
                    return
            except Exception as exc:
                last_exc = exc
            await asyncio.sleep(0.3)
    raise RuntimeError(f"Chrome did not become CDP-ready on port {port} within {timeout}s: {last_exc}")


def recover_quarantined_profile(profile_dir: str | None) -> None:
    """Undo Chrome's own profile-downgrade quarantine before it is launched into.

    When a Chrome binary OLDER than the one that last wrote a persistent
    ``--user-data-dir`` launches against it, Chrome assumes the profile was
    touched by a newer, incompatible version and moves the real profile data
    into a sibling ``<name>.CHROME_DELETE`` folder (meaning to delete it
    later), starting the browser on an empty, signed-out profile instead. On
    a machine where Chrome auto-updates in place between separate launches
    (e.g. a human's interactive login window vs. a worker's own launch, or
    simply two launches on different days), this silently discards a just-
    completed sign-in every time version resolution happens to pick an older
    build than the one that ran last. Every platform here shares one
    persistent profile per marketplace/site across many launches, so this
    check runs before each one, restoring the quarantined copy if it is
    newer than what is live -- the user never needs to notice this happened.
    """
    if not profile_dir:
        return
    profile_path = Path(profile_dir)
    if not profile_path.is_dir():
        return
    quarantine = profile_path / f"{profile_path.name}.CHROME_DELETE"
    quarantine_default = quarantine / "Default"
    if not quarantine_default.is_dir():
        return
    live_default = profile_path / "Default"
    try:
        quarantine_mtime = quarantine_default.stat().st_mtime
        live_mtime = live_default.stat().st_mtime if live_default.is_dir() else 0
    except OSError:
        return
    if quarantine_mtime <= live_mtime:
        return  # the quarantined copy isn't newer -- nothing real to recover
    _log.warning(
        "event=chrome_profile_quarantine_recovered profile=%s message=Chrome quarantined "
        "this profile's session data (its own version-downgrade protection, usually "
        "triggered by Chrome auto-updating between launches) -- restoring the quarantined "
        "copy so a completed sign-in is not silently lost.",
        profile_dir,
    )
    stamp = int(time.time())
    try:
        if live_default.is_dir():
            live_default.rename(profile_path / f"Default.pre_recovery_{stamp}")
        shutil.copytree(quarantine_default, live_default)
        for fname in ("Last Version", "Local State"):
            src = quarantine / fname
            if src.is_file():
                shutil.copy2(src, profile_path / fname)
        # Mark it handled, not deleted, so the original is always still inspectable.
        quarantine.rename(profile_path / f"{quarantine.name}.recovered_{stamp}")
    except OSError as exc:
        _log.warning("event=chrome_profile_quarantine_recovery_failed profile=%s error=%s",
                     profile_dir, exc)


# Pure, regenerable GPU/shader caches Chrome keeps inside a persistent
# profile. On every version change of the installed Chrome binary (which
# happens silently via auto-update between separate launches -- the same
# condition recover_quarantined_profile handles for the rest of the
# profile), Chrome tries to invalidate these by moving them into a sibling
# "<profile>.CHROME_DELETE" directory before deleting them. That move can
# itself fail with "Access is denied" (seen in practice against
# GPUPersistentCache/ShaderCache/DawnGraphiteCache -- most likely a
# still-open handle from a GPU process, antivirus scan, or search indexer),
# which aborts the whole Chrome launch outright rather than just skipping
# the cache. Since every one of these directories is a disk cache Chrome
# recreates from scratch on first use, removing them ourselves before each
# launch is always safe and means Chrome never has to perform that
# failure-prone move in the first place.
_GPU_CACHE_DIR_NAMES = ("GPUPersistentCache", "ShaderCache", "GrShaderCache", "DawnGraphiteCache")


def clear_gpu_shader_caches(profile_dir: str | None) -> None:
    """Remove ``profile_dir``'s on-disk GPU/shader caches so a Chrome-version
    change can't abort the launch trying (and failing) to migrate them."""
    if not profile_dir:
        return
    profile_path = Path(profile_dir)
    if not profile_path.is_dir():
        return
    for name in _GPU_CACHE_DIR_NAMES:
        cache_dir = profile_path / name
        if not cache_dir.is_dir():
            continue
        try:
            shutil.rmtree(cache_dir)
        except OSError as exc:
            _log.warning("event=gpu_shader_cache_clear_failed profile=%s dir=%s error=%s",
                         profile_dir, name, exc)


def _pids_holding_profile(profile_dir: str) -> list[int]:
    """Chrome/Chromium processes whose command line actually names
    ``profile_dir`` as their ``--user-data-dir``, i.e. a genuinely still-
    running browser on this exact persistent profile (not just any Chrome
    process)."""
    try:
        import psutil  # noqa: PLC0415 -- optional, only needed for this check
    except ImportError:
        return []
    target = str(Path(profile_dir).resolve())
    pids: list[int] = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if "chrome" not in name and "chromium" not in name:
                continue
            cmdline = proc.info.get("cmdline") or []
            for arg in cmdline:
                if arg.startswith("--user-data-dir="):
                    try:
                        if str(Path(arg.split("=", 1)[1]).resolve()) == target:
                            pids.append(proc.info["pid"])
                    except OSError:
                        pass
                    break
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return pids


def pids_holding_profile(profile_dir: str | None) -> list[int]:
    """Public wrapper around :func:`_pids_holding_profile` for callers outside
    this module -- e.g. a login_flow's pre-launch check, to tell a profile
    that's genuinely in use by a live (often headless, window-less) worker
    job apart from a stale leftover lock, and say so clearly instead of
    attempting the launch and surfacing Playwright's generic
    TargetClosedError."""
    if not profile_dir:
        return []
    return _pids_holding_profile(profile_dir)


def clear_stale_singleton_lock(profile_dir: str | None) -> None:
    """Remove Chrome's own ``Singleton*`` instance-lock files from a
    persistent profile when no Chrome process is actually still running on
    it.

    Chrome writes ``SingletonLock``/``SingletonCookie``/``SingletonSocket``
    into a ``--user-data-dir`` while it runs, and deletes them again on a
    clean exit. If the process that held them is killed/crashes instead
    (e.g. this app's own background launch dies mid-navigation, or the host
    machine loses power), they are left behind -- the next launch on that
    same profile then finds what looks like "another instance already
    running" and can fail outright (Playwright surfaces this as the
    browser/context appearing to close immediately) even though nothing is
    actually using the profile any more. Every platform here reuses one
    persistent profile per marketplace/site across many separate launches
    (a worker's own run, an interactive login window, a manual verification
    click), so this is checked before each one, exactly like
    :func:`recover_quarantined_profile` handles the sibling
    version-downgrade-quarantine issue."""
    if not profile_dir:
        return
    profile_path = Path(profile_dir)
    if not profile_path.is_dir():
        return
    lock_names = ("SingletonLock", "SingletonCookie", "SingletonSocket")
    locks = [profile_path / name for name in lock_names]
    if not any(p.exists() for p in locks):
        return
    if _pids_holding_profile(profile_dir):
        return  # a real, live Chrome process still owns this profile -- leave it alone
    _log.warning(
        "event=chrome_stale_singleton_lock_cleared profile=%s message=removed Chrome's "
        "instance-lock files left behind by a previous browser process that did not exit "
        "cleanly (no live process on this profile was found)",
        profile_dir,
    )
    for p in locks:
        try:
            p.unlink()
        except OSError:
            pass


async def launch_direct_chrome(
    pw,
    *,
    profile_dir: str | None,
    headless: bool,
    user_agent: str | None = None,
    locale: str | None = None,
    proxy: dict | None = None,
    extra_args: list[str] | None = None,
    viewport: dict | None = None,
):
    """Spawn the OS-installed Chrome directly (bypassing Playwright's own
    browser-launch mechanism entirely) and attach Playwright to it over CDP.

    Returns a Playwright ``BrowserContext`` whose ``.close()`` also terminates
    the spawned Chrome process, so every existing ``await ctx.close()`` call
    site needs no change to clean up correctly."""
    chrome_path = find_chrome_executable()
    if not chrome_path:
        raise RuntimeError(
            "No installed Google Chrome / Chromium executable could be found on this "
            "system (checked PATH and common install locations). Set the CHROME_PATH "
            "environment variable to its full path to enable this fallback."
        )
    port = _free_port()
    user_data_dir = profile_dir or str(Path(tempfile.gettempdir()) / f"wde-chrome-fallback-{port}")
    Path(user_data_dir).mkdir(parents=True, exist_ok=True)

    args = [
        chrome_path,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    # Chrome's zygote host refuses to start at all as root without this flag
    # ("Running as root without --no-sandbox is not supported") -- every
    # worker container in this deployment runs as root, and this subprocess
    # launch (unlike Playwright's own launcher) never adds it automatically.
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        args.append("--no-sandbox")
    if headless:
        args.append("--headless=new")
    if user_agent:
        args.append(f"--user-agent={user_agent}")
    if locale:
        args.append(f"--lang={locale}")
    if proxy and proxy.get("server"):
        args.append(f"--proxy-server={proxy['server']}")
        if proxy.get("username") or proxy.get("password"):
            _log.warning("event=direct_chrome_proxy_auth_unsupported message=proxy credentials "
                         "cannot be applied to a directly-launched Chrome; only the proxy server "
                         "route is used, not username/password authentication")
    if extra_args:
        args.extend(extra_args)

    _log.warning("event=direct_chrome_launch path=%s port=%d profile=%s headless=%s",
                 chrome_path, port, user_data_dir, headless)
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        await _wait_cdp_ready(port)
        browser = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
    except Exception:
        proc.terminate()
        raise

    ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
    if viewport:
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.set_viewport_size(viewport)
        except Exception as exc:
            _log.warning("event=direct_chrome_viewport_failed error=%s", exc)

    original_close = ctx.close

    async def _close_and_terminate(*a, **kw):
        try:
            await original_close(*a, **kw)
        finally:
            try:
                if proc.poll() is None:
                    proc.terminate()
            except Exception:
                pass

    ctx.close = _close_and_terminate  # type: ignore[method-assign]
    return ctx


async def with_chrome_fallback(
    launch_fn,
    *,
    platform: str,
    pw,
    profile_dir: str | None,
    headless: bool,
    user_agent: str | None = None,
    locale: str | None = None,
    proxy: dict | None = None,
    viewport: dict | None = None,
    extra_args: list[str] | None = None,
):
    """Call ``launch_fn()`` -- a platform's own normal Playwright launch,
    completely unchanged. If Playwright itself cannot launch/attach a browser
    (blocked, missing browser binaries, sandbox/policy restrictions, or any
    other launch-time failure -- not a page-load or scraping error, which
    ``launch_fn`` never raises), automatically fall back to starting the
    installed Google Chrome directly and attaching over CDP, so scraping can
    continue either way. ``launch_fn`` must be a zero-argument coroutine
    function returning a ``BrowserContext``.

    When ``profile_dir`` is a persistent profile, this is also the single
    chokepoint every platform engine's own job launch passes through, so it
    doubles as the one place that acquires exclusive ownership of it via
    ``app.platforms.browser_profile_manager`` before touching anything on
    disk -- waits its turn (blocking) if another launch (a job, or an
    interactive login/verification window) currently holds it, instead of
    racing it and surfacing a confusing raw Playwright launch failure. The
    lock is held for the returned context's whole lifetime, released when it
    is eventually closed (``ctx.close`` is wrapped to do so, same pattern
    ``launch_direct_chrome`` already uses to also terminate its spawned
    process) -- never just for the duration of this function call."""
    token = None
    if profile_dir:
        token = await browser_profile_manager.acquire_blocking(profile_dir, owner=f"job:{platform}")
    try:
        recover_quarantined_profile(profile_dir)
        clear_stale_singleton_lock(profile_dir)
        clear_gpu_shader_caches(profile_dir)
        try:
            ctx = await launch_fn()
        except Exception as exc:
            _log.warning(
                "event=playwright_launch_failed platform=%s error=%s "
                "message=falling back to a directly-launched Chrome over CDP",
                platform, redact_credentials(exc),
            )
            ctx = await launch_direct_chrome(
                pw, profile_dir=profile_dir, headless=headless, user_agent=user_agent,
                locale=locale, proxy=proxy, extra_args=extra_args, viewport=viewport,
            )
    except Exception:
        if token is not None:
            await browser_profile_manager.release(profile_dir, token)
        raise
    if token is not None:
        original_close = ctx.close

        async def _close_and_release(*a, **kw):
            try:
                await original_close(*a, **kw)
            finally:
                await browser_profile_manager.release(profile_dir, token)

        ctx.close = _close_and_release  # type: ignore[method-assign]
    return ctx
