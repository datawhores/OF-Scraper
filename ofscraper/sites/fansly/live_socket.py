"""Fansly's main socket (``wss://wsv3.fansly.com/?v=3``), read by ``--live-watch`` to check at once.

The site keeps this socket open and Fansly pushes events on it; the site sends only the login frame and the
keep-alive, and so does this. A streaming event (service 45) or a stream notification (a 45xxx notification
type) makes the watcher check who is live straight away. Nothing is read from the event itself: the check
asks ``streaming/followingstreams/online`` as the timed checks do, and those carry on as before.
"""

import asyncio
import json
import logging
import random
import time

from ofscraper.sites.fansly import live_chat

log = logging.getLogger("shared")

WS_URL = "wss://wsv3.fansly.com/?v=3"
STREAMING_SERVICE = 45  # the site's ServiceIds.StreamingService
NOTIFICATION_SERVICE = 9  # ServiceIds.NotificationService
WAIT_MAX = 600  # seconds between tries at most, after repeated drops
STEADY = 60  # a connection that lasted this long resets the wait


def _loads(value):
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _events(frame):
    """The service events in one frame: ``(serviceId, event)`` pairs, a batch read frame by frame."""
    msg = _loads(frame)
    if not isinstance(msg, dict):
        return
    if msg.get("t") == live_chat.TYPE_BATCH:
        batch = _loads(msg.get("d"))
        for inner in batch if isinstance(batch, list) else ():
            yield from _events(inner)
    elif msg.get("t") == live_chat.TYPE_SERVICE_EVENT:
        d = _loads(msg.get("d")) or {}
        if isinstance(d, dict):
            yield d.get("serviceId"), _loads(d.get("event")) or {}


def about_a_stream(service_id, event) -> bool:
    """A streaming event, or a notification whose type is in the streaming range (45xxx)."""
    if service_id == STREAMING_SERVICE:
        return True
    if service_id == NOTIFICATION_SERVICE and isinstance(event, dict):
        kind = (event.get("notification") or {}).get("type") if isinstance(event.get("notification"), dict) else None
        return isinstance(kind, int) and kind // 1000 == STREAMING_SERVICE
    return False


def _refused(frame):
    """The code of an error frame (Fansly refusing the login), else None."""
    msg = _loads(frame)
    if isinstance(msg, dict) and msg.get("t") == live_chat.TYPE_ERROR:
        d = _loads(msg.get("d"))
        return d.get("code", "unknown") if isinstance(d, dict) else "unknown"
    return None


async def _session(ws, token, on_stream, ping_interval):
    """One connection: log in, keep it alive, check on every stream event. False when Fansly refuses."""

    async def ping():
        low, high = ping_interval
        while True:
            await asyncio.sleep(random.uniform(low, high))
            await ws.send(live_chat.PING)

    async def read():
        while True:
            frame = await ws.recv()
            if frame is None:
                return True
            code = _refused(frame)
            if code is not None:
                log.warning(f"Fansly closed its live-event connection (code {code}); the timed checks carry on")
                return False
            for service_id, event in _events(frame):
                if about_a_stream(service_id, event):
                    log.debug(f"Fansly sent a streaming event (service {service_id}); checking who is live")
                    on_stream()

    tasks = []
    try:
        await ws.send(live_chat.auth_frame(token))
        tasks = [asyncio.create_task(read()), asyncio.create_task(ping())]
        # a keep-alive that can't be sent ends it too: nothing more may arrive to tell
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        return next(task for task in tasks if task in done).result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await ws.close()


async def listen(connect, token, on_stream, wait=5, ping_interval=live_chat.PING_INTERVAL):
    """Keep the socket open until cancelled, logging in again after a drop (waits double, up to
    ``WAIT_MAX``). Stops for good when Fansly refuses the login."""
    delay = wait
    told = False
    while True:
        try:
            ws = await connect()
            started = time.monotonic()
            if not told:
                log.info("Listening for Fansly's live events")
                told = True
            if not await _session(ws, token, on_stream, ping_interval):
                return
            # one dropped straight after the login waits longer each time, as a failed connect does
            delay = wait if time.monotonic() - started >= STEADY else min(max(delay * 2, wait), WAIT_MAX)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug(f"Fansly's live-event connection failed: {type(e).__name__}: {e}")
            delay = min(max(delay * 2, wait), WAIT_MAX)
        await asyncio.sleep(delay)
