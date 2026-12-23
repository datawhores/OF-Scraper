"""Scans take turns: a daemon pass and the short scans of --download-new run in
separate processes, and both at once could write the same file."""

import asyncio
import contextlib
import threading

_turn = threading.Lock()


@contextlib.contextmanager
def scanning():
    """For the main thread. It waits in short steps, so Ctrl+C still works on Windows."""
    while not _turn.acquire(timeout=1):
        pass
    try:
        yield
    finally:
        _turn.release()


@contextlib.asynccontextmanager
async def scanning_async():
    """The same on an event loop, which goes on with its other work meanwhile."""
    while not _turn.acquire(blocking=False):
        await asyncio.sleep(1)
    try:
        yield
    finally:
        _turn.release()
