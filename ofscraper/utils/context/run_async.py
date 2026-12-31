import asyncio
from collections.abc import Callable, Coroutine
from typing import Any, ParamSpec

import ofscraper.utils.system.system as system

P = ParamSpec("P")


def run(coro: Callable[P, Coroutine[Any, Any, Any]]) -> Callable[P, Any]:
    def inner(*args: P.args, **kwargs: P.kwargs) -> Any:
        try:
            # Get the loop or create a new one
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = system.new_event_loop()
            asyncio.set_event_loop(loop)
        if not loop.is_running():
            # Use run_until_complete for the top-level coro
            return loop.run_until_complete(coro(*args, **kwargs))
        # If the loop is ALREADY running (nested call), just return the coro
        return coro(*args, **kwargs)

    return inner
