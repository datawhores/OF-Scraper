"""Check a creator the moment OnlyFans' socket says their stream started (``--live-watch``).

``hidden_stream_start`` comes about a second after a stream starts. It isn't known whether the stream can be joined
by then, so the creator is asked about for about two minutes, with one small request each time, until they're
recorded. The timed checks go on as before, in case the event doesn't come.
"""

import asyncio
import logging

log = logging.getLogger("shared")

EVENT = "hidden_stream_start"
WAITS = (3, 3, 5, 5, 10, 10, 20, 30, 30)  # seconds between one creator's checks


class StreamStarts:
    """Handles the start events. ``is_live(account_id)`` asks OnlyFans about one creator."""

    def __init__(self, watcher, is_live):
        self.watcher = watcher
        self.is_live = is_live
        self.watched = None  # account ids, once the watcher has said whom it watches
        self.tasks = {}

    def on_poll(self, state=None, site=None, targets=None, **_):
        """A ``live_poll`` subscriber: keeps the creators each check is about."""
        if state == "targets" and site == "onlyfans" and targets is not None:
            self.watched = {str(t["accountId"]) for t in targets if t.get("accountId") is not None}

    def on_start(self, event):
        """The socket's handler."""
        uid = str(event["user_id"])
        if uid in self.tasks or (self.watched is not None and uid not in self.watched):
            return
        task = self.tasks[uid] = asyncio.create_task(self._follow(uid))
        task.add_done_callback(lambda _: self.tasks.pop(uid, None))

    def _settled(self, uid: str) -> bool:
        """Nothing to ask for: recorded already, stopped by the user, or no recording could start."""
        w = self.watcher
        return uid in w.active or uid in w.suppressed or w.paused or len(w.active) >= w.max_concurrent

    async def _follow(self, uid: str):
        clock = asyncio.get_running_loop().time
        began, live = clock(), False
        log.debug("OnlyFans says a stream started; checking now")
        for wait in (*WAITS, 0):
            if not self._settled(uid) and await self.is_live(uid):
                if not live:
                    live = True
                    log.debug(f"The stream was live {clock() - began:.1f}s after OnlyFans announced it")
                self.watcher.request_poll()
            await asyncio.sleep(wait)

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
