import asyncio
import logging
import os
import platform
import sys

try:
    import resource
except ImportError:  # Windows has no POSIX resource module
    resource = None

import psutil
from setproctitle import setproctitle

DEFAULT_OPEN_FILE_LIMIT = 4096
_FALLBACK_OPEN_FILE_LIMIT = 1024


def getcpu_count():
    if platform.system() != "Darwin":
        return len(psutil.Process().cpu_affinity())
    else:
        return psutil.cpu_count()


def new_event_loop():
    """A new event loop: uvloop on Linux, asyncio's default elsewhere."""
    if platform.system() == "Linux":
        import uvloop

        return uvloop.new_event_loop()
    return asyncio.new_event_loop()


def set_eventloop():
    # Event loop policies are deprecated from 3.14 and removed in 3.16; there
    # loops come from new_event_loop() instead. get_event_loop() no longer
    # creates a loop on 3.14+, so run_async falls through to it.
    if platform.system() == "Linux" and sys.version_info < (3, 14):
        import uvloop

        asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
    # the main thread's loop, which run_async runs the app's coroutines on
    asyncio.set_event_loop(new_event_loop())


def get_dupe_ofscraper():
    log = logging.getLogger("shared")
    found = []
    my_pid = os.getpid()
    for proc in psutil.process_iter(attrs=["name", "pid"]):
        info = proc.info
        if info.get("pid") == my_pid or info.get("name") != "OF-Scraper":
            continue
        try:
            if proc.status() == "running":
                found.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    if found:
        log.debug(f"Duplicated Processes {found}")
    return found


def setName():
    log = logging.getLogger("shared")
    try:
        setproctitle("OF-Scraper")
    except Exception as E:
        log.debug(f"Couldn't set the process name: {E}")


def raise_open_file_limit(target: int = DEFAULT_OPEN_FILE_LIMIT) -> int | None:
    """Raise the process soft open-file limit (RLIMIT_NOFILE) on POSIX.

    macOS defaults to a soft limit of 256 file descriptors, which concurrent
    downloads (especially multi-segment Fansly streams) can exhaust with
    EMFILE (Errno 24). Raises soft up to ``target`` without exceeding the hard
    limit or lowering an already-higher soft limit. No-op on Windows.
    """
    if resource is None or not hasattr(resource, "RLIMIT_NOFILE"):
        return None
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    except (OSError, ValueError):
        return None
    infinity = getattr(resource, "RLIM_INFINITY", -1)
    if soft == infinity or soft >= target:
        return soft
    cap = target if hard == infinity else min(target, hard)
    if cap <= soft:
        return soft
    candidates = [cap]
    if cap > _FALLBACK_OPEN_FILE_LIMIT > soft:
        candidates.append(_FALLBACK_OPEN_FILE_LIMIT)
    log = logging.getLogger("shared")
    for desired in candidates:
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (desired, hard))
            return desired
        except (OSError, ValueError) as exc:
            log.debug(
                f"Could not raise open-file limit from {soft} to {desired}: {exc}"
            )
    return soft
