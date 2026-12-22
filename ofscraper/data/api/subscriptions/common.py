r"""

 _______  _______         _______  _______  _______  _______  _______  _______  _______
(  ___  )(  ____ \       (  ____ \(  ____ \(  ____ )(  ___  )(  ____ )(  ____ \(  ____ )
| (   ) || (    \/       | (    \/| (    \/| (    )|| (   ) || (    )|| (    \/| (    )|
| |   | || (__     _____ | (_____ | |      | (____)|| (___) || (____)|| (__    | (____)|
| |   | ||  __)   (_____)(_____  )| |      |     __)|  ___  ||  _____)|  __)   |     __)
| |   | || (                   ) || |      | (\ (   | (   ) || (      | (      | (\ (
| (___) || )             /\____) || (____/\| ) \ \__| )   ( || )      | (____/\| ) \ \__
(_______)|/              \_______)(_______/|/   \__/|/     \||/       (_______/|/   \__/

"""

import asyncio
import logging
import traceback

import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings

log = logging.getLogger("shared")


def get_user_list_helper():
    return settings.get_settings().userlist


def get_black_list_helper():
    return settings.get_settings().blacklist


async def sort_list(c) -> list:
    url = of_env.getattr("sortSubscriptions")
    try:
        async with c.requests_async(
            method="post",
            json={"order": "users.name", "direction": "desc", "type": "all"},
        ) as _:
            pass
    except asyncio.TimeoutError:
        raise Exception(f"Task timed out {url}")
    except Exception as E:
        log.traceback_(E)
        log.traceback_(traceback.format_exc())
        raise E


def why_it_failed(error) -> str:
    """Why a request for subscriptions or a creator failed, and what to check."""
    # imported here: init's own imports lead back to this package
    from ofscraper.data.api.init import unavailable_message

    # a failure to connect says nothing about the login
    why = unavailable_message(error)
    if why:
        return why
    status = getattr(error, "status", None)
    reason = f"HTTP {status}" if status else str(error) or type(error).__name__
    return (
        f"The request failed ({reason}). Try again, and if it keeps happening,"
        " check that the login in auth.json is still valid"
    )
