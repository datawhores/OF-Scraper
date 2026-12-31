"""Mark chosen creators' chats as read as their messages arrive (``--mark-read``).

OnlyFans' own socket says when a message comes in (see ``site_socket``). Only a message from a named creator leads
to a request, which marks that one chat as read.

The named chats are also checked at the start, when the list of creators changes (see ``watch_list``) and every hour,
for messages the socket didn't report.
"""

import asyncio
import logging
from urllib.parse import quote

import ofscraper.utils.of_env.of_env as of_env

log = logging.getLogger("shared")

EVENT = "api2_chat_message"
SWEEP_EVERY = 3600


def clean_names(names) -> list:
    """Usernames as OnlyFans writes them, each once."""
    names = (str(name).strip().removeprefix("@").lower() for name in names or ())
    return list(dict.fromkeys(name for name in names if name))


async def _read(c, url) -> dict:
    async with c.requests_async(url=url) as r:
        data = await r.json_() if 200 <= r.status < 300 else None
    return data if isinstance(data, dict) else {}


NOT_FOUND = "{} wasn't found on OnlyFans, so their messages stay unread"


async def find_ids(c, names, not_found) -> tuple[dict, list]:
    """The creators as ``{account id: username}``, and the names whose lookup failed, to try again. One that doesn't
    exist is named in the log."""
    found, failed = {}, []
    for name in names:
        try:
            uid = (await _read(c, of_env.getattr("profileEP").format(quote(name, safe="")))).get("id")
        except Exception as e:
            log.debug(f"Reading {name}'s profile failed: {type(e).__name__}")
            failed.append(name)
            continue
        if uid is None:
            log.warning(not_found.format(name))
        else:
            found[str(uid)] = name
    return found, failed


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
    for uid, name in list(creators.items()):
        try:
            unread = (await _read(c, of_env.getattr("CHAT_URL").format(uid))).get("unreadMessagesCount")
        except Exception as e:
            log.debug(f"Reading {name}'s chat failed: {type(e).__name__}")
            continue
        if unread:
            await mark(c, uid, name)


def sender(message) -> str | None:
    """The account id a new message came from, or None when it doesn't say."""
    try:
        return str(message["fromUser"]["id"])
    except (KeyError, TypeError):
        return None


async def run(c, wanted, messages: asyncio.Queue):
    """Keep the chats of a ``WatchList``'s creators read until cancelled. ``messages`` gets each new message from the
    socket."""
    creators = wanted.creators

    async def arrivals():
        await wanted.looked_up.wait()
        while True:
            uid = sender(await messages.get())
            if uid in creators:
                await mark(c, uid, creators[uid])

    async def sweeps():
        before = []
        while True:
            now = list(creators.values())
            is_all = bool(getattr(wanted, "is_all", False))
            if now != before:
                if is_all and now:
                    log.info(f"Marking messages from all active creators ({len(now)}) as read")
                elif now:
                    log.info(f"Marking messages from {', '.join(now)} as read")
                else:
                    log.info("No longer marking messages as read")
                before = now
            if is_all and len(now) > 25:
                log.debug(
                    f"Skipping bulk unread sweep for {len(now)} active creators; "
                    "marking incoming messages as they arrive"
                )
            else:
                await sweep(c, creators)
            await wanted.wait_for_change(SWEEP_EVERY)

    await asyncio.gather(wanted.follow(c), arrivals(), sweeps())
