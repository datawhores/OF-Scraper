"""Run app code that starts its own event loop from a Textual screen."""

from __future__ import annotations

import asyncio
import contextvars
import threading
from collections.abc import Callable
from concurrent.futures import Future, wait

from ofscraper.tui.errors import log_unexpected


def run_outside_event_loop(runner: Callable[[], None]) -> None:
    """Run ``runner`` on its own thread and wait for it.

    InquirerPy's prompts and the functions wrapped with ``run_async.run``
    start an event loop; that can't happen on the TUI's thread while Textual's
    loop is running: a prompt raises, and ``run`` hands back a coroutine
    instead of the result. Anything the runner raises is raised again here.
    """
    done: Future[None] = Future()
    # with the context, so that Esc leaves the prompts (see cancel_scope)
    context = contextvars.copy_context()

    def work() -> None:
        try:
            try:
                context.run(runner)
            finally:
                _close_loop()
        except BaseException as exc:  # noqa: BLE001 - raised again by the waiting thread
            done.set_exception(exc)
        else:
            done.set_result(None)

    # a daemon, so that a second Ctrl+C can quit while it still runs
    threading.Thread(target=work, daemon=True, name="ofscraper-outside-loop").start()
    # in short waits: Windows doesn't deliver Ctrl+C during a long one. Not
    # join(): a Ctrl+C in it can mark the thread as ended while it runs
    while not done.done():
        wait([done], timeout=0.1)
    done.result()


def _close_loop() -> None:
    """Close the loop ``run_async.run`` made for this thread, if it made one.

    As ``asyncio.Runner`` closes its own, but an error here is logged: raised,
    it would hide the runner's.
    """
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        return
    try:
        if not loop.is_closed():
            loop.run_until_complete(_finish_tasks())
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.run_until_complete(loop.shutdown_default_executor())
    except Exception as exc:  # noqa: BLE001 - logged with its traceback by log_unexpected
        log_unexpected("Closing the event loop", exc)
    finally:
        loop.close()
        asyncio.set_event_loop(None)


async def _finish_tasks() -> None:
    """Cancel what the runner left running, and wait for it to end."""
    tasks = asyncio.all_tasks() - {asyncio.current_task()}
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
