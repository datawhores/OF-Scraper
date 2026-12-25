"""OnlyFans' own socket, the one the site keeps open to hear what happens as it happens.

The address and login come from ``users/ws-auth``. Each message is a JSON object whose keys say what it's about, such
as ``hidden_stream_start`` or ``api2_chat_message``. A small "who's online" request every 20 seconds, as the site
sends, keeps the connection open.
"""

import asyncio
import contextlib
import json
import logging

import ofscraper.utils.of_env.of_env as of_env

log = logging.getLogger("shared")

PING_EVERY = 20
LOGIN_WAIT = 30
QUIET_MAX = 90  # each ping gets an answer, so a longer silence means the connection is dead
WAIT_MIN = 5
WAIT_MAX = 600


def dispatch(text, handlers: dict):
    """Give each part of a message to its handlers. One that fails doesn't stop the rest."""
    try:
        message = json.loads(text)
    except ValueError:
        return
    if not isinstance(message, dict):
        return
    for key, takers in handlers.items():
        for handler in takers if key in message else ():
            try:
                handler(message[key])
            except Exception as e:
                log.debug(f"Handling OnlyFans' {key} event failed: {type(e).__name__}")


@contextlib.contextmanager
def also(handlers: dict, more: dict):
    """Call each of ``more[key]`` too, until the block ends."""
    for key, handler in more.items():
        handlers.setdefault(key, []).append(handler)
    try:
        yield
    finally:
        for key, handler in more.items():
            handlers[key].remove(handler)


async def _ping(ws):
    while True:
        await asyncio.sleep(PING_EVERY)
        await ws.send_str(json.dumps({"act": "get_onlines", "ids": []}))


async def _connection(c, handlers: dict, user_agent: str, proxy: str | None):
    """One connection, until it closes."""
    import aiohttp

    async with c.requests_async(url=of_env.getattr("WS_AUTH_URL")) as r:
        auth = await r.json_() if 200 <= r.status < 300 else None
    if not isinstance(auth, dict) or not auth.get("wsUrl") or not auth.get("wsAuthToken"):
        raise ConnectionError("OnlyFans gave no socket address")
    async with aiohttp.ClientSession() as http, http.ws_connect(
        auth["wsUrl"], headers={"User-Agent": user_agent or "", "Origin": "https://onlyfans.com"}, proxy=proxy or None
    ) as ws:
        await ws.send_str(json.dumps({"act": "connect", "token": auth["wsAuthToken"]}))
        reply = await ws.receive(timeout=LOGIN_WAIT)
        if reply.type != aiohttp.WSMsgType.TEXT or '"connected"' not in reply.data:
            raise ConnectionError("OnlyFans' socket refused the login")
        log.debug("Listening to OnlyFans' live events")
        ping = asyncio.create_task(_ping(ws))
        try:
            while True:
                msg = await ws.receive(timeout=QUIET_MAX)
                if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED,
                                aiohttp.WSMsgType.ERROR):
                    return
                if msg.type == aiohttp.WSMsgType.TEXT:
                    dispatch(msg.data, handlers)
        finally:
            ping.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await ping


async def listen(c, handlers: dict, user_agent: str = "", proxy: str | None = None):
    """Call each of ``handlers[key]`` with the value as messages arrive, connecting again whenever the socket closes.

    Handlers are plain functions and must return at once: the next message waits for them."""
    clock = asyncio.get_running_loop().time
    wait = WAIT_MIN
    while True:
        started = clock()
        try:
            await _connection(c, handlers, user_agent, proxy)
        except Exception as e:
            # the kind only: an error's text can hold the socket's address
            log.debug(f"OnlyFans' socket failed: {type(e).__name__}")
        wait = WAIT_MIN if clock() - started > 60 else min(wait * 2, WAIT_MAX)
        await asyncio.sleep(wait)
