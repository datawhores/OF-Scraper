"""Mark chosen creators' chats as read as their messages arrive (``--mark-read``).

OnlyFans' own socket, the one the site keeps open, says when a message comes in. The address and login come from
``users/ws-auth``; a small "who's online" request every 20 seconds, as the site sends, keeps it open. Only a
message from a named creator leads to a request, which marks that one chat as read.

The named chats are also checked at the start and every hour, for messages the socket didn't report.
"""

import asyncio
import contextlib
import json
import logging
from urllib.parse import quote

import ofscraper.utils.of_env.of_env as of_env

log = logging.getLogger("shared")

SWEEP_EVERY = 3600
PING_EVERY = 20
LOGIN_WAIT = 30
QUIET_MAX = 90  # each ping gets an answer, so a longer silence means the connection is dead
WAIT_MIN = 5
WAIT_MAX = 600


def clean_names(names) -> list:
    """Usernames as OnlyFans writes them, each once."""
    names = (str(name).strip().removeprefix("@").lower() for name in names or ())
    return list(dict.fromkeys(name for name in names if name))


async def _read(c, url) -> dict:
    async with c.requests_async(url=url) as r:
        data = await r.json_() if 200 <= r.status < 300 else None
    return data if isinstance(data, dict) else {}


async def find_ids(c, names) -> dict:
    """The account id of each creator, as ``{id: username}``. One that can't be found is named in the log."""
    found = {}
    for name in names:
        try:
            uid = (await _read(c, of_env.getattr("profileEP").format(quote(name, safe="")))).get("id")
        except Exception as e:
            log.debug(f"Reading {name}'s profile failed: {type(e).__name__}")
            uid = None
        if uid is None:
            log.warning(f"--mark-read: {name} wasn't found on OnlyFans, so their messages stay unread")
        else:
            found[str(uid)] = name
    return found


async def mark(c, uid: str, name: str) -> bool:
    """Mark one chat as read. A failure is only logged: the next check tries again."""
    try:
        async with c.requests_async(url=of_env.getattr("CHAT_READ_URL").format(uid), method="post") as r:
            done = 200 <= r.status < 300 and bool((await r.json_()).get("success"))
    except Exception as e:
        log.debug(f"Marking {name}'s chat as read failed: {type(e).__name__}")
        return False
    log.debug(f"{name}'s chat {'marked as read' if done else 'could not be marked as read'}")
    return done


async def sweep(c, creators: dict):
    """Mark the named chats that have unread messages."""
    for uid, name in creators.items():
        try:
            unread = (await _read(c, of_env.getattr("CHAT_URL").format(uid))).get("unreadMessagesCount")
        except Exception as e:
            log.debug(f"Reading {name}'s chat failed: {type(e).__name__}")
            continue
        if unread:
            await mark(c, uid, name)


def sender(text) -> str | None:
    """The account id that sent the new message this socket text reports, or None for anything else."""
    try:
        return str(json.loads(text)["api2_chat_message"]["fromUser"]["id"])
    except (ValueError, KeyError, TypeError):
        return None


async def _ping(ws):
    while True:
        await asyncio.sleep(PING_EVERY)
        await ws.send_str(json.dumps({"act": "get_onlines", "ids": []}))


async def _connection(c, creators: dict, user_agent: str, proxy: str | None):
    """One connection, until it closes."""
    import aiohttp

    auth = await _read(c, of_env.getattr("WS_AUTH_URL"))
    if not auth.get("wsUrl") or not auth.get("wsAuthToken"):
        raise ConnectionError("OnlyFans gave no socket address")
    async with aiohttp.ClientSession() as http, http.ws_connect(
        auth["wsUrl"], headers={"User-Agent": user_agent or "", "Origin": "https://onlyfans.com"}, proxy=proxy or None
    ) as ws:
        await ws.send_str(json.dumps({"act": "connect", "token": auth["wsAuthToken"]}))
        reply = await ws.receive(timeout=LOGIN_WAIT)
        if reply.type != aiohttp.WSMsgType.TEXT or '"connected"' not in reply.data:
            raise ConnectionError("OnlyFans' socket refused the login")
        log.debug("Listening for new OnlyFans messages")
        ping = asyncio.create_task(_ping(ws))
        try:
            while True:
                msg = await ws.receive(timeout=QUIET_MAX)
                if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED,
                                aiohttp.WSMsgType.ERROR):
                    return
                uid = sender(msg.data) if msg.type == aiohttp.WSMsgType.TEXT else None
                if uid in creators:
                    await mark(c, uid, creators[uid])
        finally:
            ping.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await ping


async def listen(c, creators: dict, user_agent: str = "", proxy: str | None = None):
    """Mark chats as messages arrive, connecting again whenever the socket closes."""
    clock = asyncio.get_running_loop().time
    wait = WAIT_MIN
    while True:
        started = clock()
        try:
            await _connection(c, creators, user_agent, proxy)
        except Exception as e:
            # the kind only: an error's text can hold the socket's address
            log.debug(f"OnlyFans' message socket failed: {type(e).__name__}")
        wait = WAIT_MIN if clock() - started > 60 else min(wait * 2, WAIT_MAX)
        await asyncio.sleep(wait)


async def run(c, names, user_agent: str = "", proxy: str | None = None):
    """Keep the named creators' chats read until cancelled."""
    creators = await find_ids(c, clean_names(names))
    if not creators:
        return
    log.info(f"Marking messages from {', '.join(creators.values())} as read")

    async def sweeps():
        while True:
            await sweep(c, creators)
            await asyncio.sleep(SWEEP_EVERY)

    await asyncio.gather(listen(c, creators, user_agent, proxy), sweeps())
