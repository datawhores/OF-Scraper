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

import functools
import itertools
import logging
import time
import traceback
from typing import Union

import aiohttp
import httpx
from xxhash import xxh128

import ofscraper.managers.manager as manager
import ofscraper.sites as sites
import ofscraper.utils.ads as ads
import ofscraper.utils.cache.cache as cache
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings
from ofscraper.managers.sessionmanager.curl_transport import CurlError

from ...utils import encoding

log = logging.getLogger("shared")
API = "Profile"


# can get profile from username or id
def scrape_profile(username: Union[int, str]) -> dict:
    with manager.Manager.session.get_ofsession() as c:
        return scrape_profile_helper(c, username)


_advertised = {}  # creator id -> the creators its messages and posts advertise, in the order seen


def saw_advertised(model_id, names):
    """Remember who a creator advertises, for in_ad_network."""
    _advertised.setdefault(model_id, {}).update(dict.fromkeys(sorted(names)))


def in_ad_network(model_id) -> bool:
    """Whether a creator's OnlyFans profile links to a known ad network
    (ads.links_to_ad_network), or to a site of its own that some of the
    creators it advertises link to as well."""
    if sites.is_fansly():
        return False
    day = time.time() // 86400
    profile = _todays_profile(model_id, day)
    own = ads.own_sites(profile)
    if not own:
        return False
    if ads.links_to_ad_network(profile):
        return True
    names = list(_advertised.get(model_id, ()))[: ads.NETWORK_LOOKUPS]
    if len(names) < ads.NETWORK_MEMBERS:
        return False
    members = (name for name in names if own & ads.own_sites(_todays_profile(name, day)))
    return len(list(itertools.islice(members, ads.NETWORK_MEMBERS))) == ads.NETWORK_MEMBERS


@functools.lru_cache(maxsize=None)
def _todays_profile(name, day) -> dict:
    """A profile, asked for at most once a day. One that couldn't be read is
    empty, so a run doesn't retry it for every post."""
    try:
        return scrape_profile(name)
    except (aiohttp.ClientError, httpx.HTTPError, CurlError, OSError, ValueError) as E:
        log.debug(f"Couldn't read the profile of {name} for block_ads: {type(E).__name__}")
        return {}


def scrape_profile_helper(c, username: Union[int, str]):
    data = cache.get(f"username_{username}", default=None)
    log.trace(f"username data: {data}")
    if data and not settings.get_settings().update_profile:
        return data
    try:
        with c.requests(of_env.getattr("profileEP").format(username)) as r:
            if r.status == 404:
                return {"username": of_env.getattr("DELETED_MODEL_PLACEHOLDER")}

            data = r.json()
            cache.set(
                f"username_{username}",
                data,
                int(of_env.getattr("PROFILE_DATA_EXPIRY")),
            )

            log.trace(f"username data: {data}")
            return data
    except Exception as E:
        log.traceback_(traceback.format_exc())
        raise E


async def scrape_profile_helper_async(c, username: Union[int, str]):
    data = cache.get(f"username_{username}", default=None)
    log.trace(f"username data: {data}")
    url = of_env.getattr("profileEP").format(username)
    if data and not settings.get_settings().update_profile:
        return data
    try:

        log.debug(f"Fetching {username} from {url}")
        async with c.requests_async(url) as r:
            if r.status == 404:
                return {"username": of_env.getattr("DELETED_MODEL_PLACEHOLDER")}
            data = await r.json_()
            cache.set(
                f"username_{username}",
                data,
                int(of_env.getattr("PROFILE_DATA_EXPIRY_ASYNC")),
            )

            log.trace(f"username data: {data}")
            return data
    except Exception as E:

        log.traceback_(traceback.format_exc())
        raise E


def parse_profile(profile: dict) -> tuple:
    # Identify valid media URLs from the raw profile dict
    media_urls = list(
        filter(
            None, [profile.get("avatar"), profile.get("header"), profile.get("profile")]
        )
    )

    output = []
    for ele in media_urls:
        # Standardizing structure and casing for hardening
        output.append(
            {
                "id": xxh128(ele.encode("utf-8")).hexdigest(),
                "postedAt": profile.get("joinDate"),
                "text": profile.get("about"),
                "responsetype": "Profile",  # Capitalized
                "mediatype": "Photo",  # Capitalized
                "value": "Free",  # Hardened value for price filtering
                "media": [
                    {
                        "id": xxh128(ele[:-1].encode("utf-8")).hexdigest(),
                        "type": "photo",
                        "canView": True,
                        "source": {"source": ele},
                        "createdAt": profile.get("joinDate"),
                    }
                ],
            }
        )

    # Keep info tuple consistent for existing profile info prints
    info = (
        encoding.encode_utf_16(profile["name"]),
        profile["username"],
        profile["id"],
        profile["joinDate"],
        profile["postsCount"],
        profile["photosCount"],
        profile["videosCount"],
        profile["audiosCount"],
        profile["archivedPostsCount"],
    )

    return output, info


def get_id(username, c=None, asked_for=None):
    c = c or manager.Manager.session.get_ofsession()
    with c as c:
        return get_id_helper(c, username, asked_for=asked_for)


def get_id_helper(c, username, asked_for=None):
    """The account id for ``username``, or None when OnlyFans has no such
    account (deleted, renamed or banned). Callers skip that creator.

    ``asked_for`` is the name the user gave, when ``username`` came from a
    profile lookup that may have replaced it with the deleted placeholder."""
    if username.isnumeric():
        return username
    if username == of_env.getattr("DELETED_MODEL_PLACEHOLDER"):
        if asked_for and asked_for != username:
            log.warning(
                f"Skipping {asked_for}: OnlyFans lists it as a deleted account,"
                " so its id is unknown"
            )
        else:
            log.warning("Skipping a deleted account: its id is unknown")
        return None
    id = cache.get(f"model_id_{username}")
    if id:
        return id
    try:

        log.info(f"Getting the account id of {username}")

        with c.requests(of_env.getattr("profileEP").format(username)) as r:
            # the session passes a 404 through instead of raising
            try:
                data = r.json()
            except ValueError:  # not JSON (JSONDecodeError, bad encoding)
                data = None
            id = data.get("id") if isinstance(data, dict) else None
            if r.status == 404 or not id:
                log.warning(
                    f"Skipping {username}: OnlyFans has no account by that name"
                    f" (HTTP {r.status}; deleted, renamed or banned)"
                )
                return None
            cache.set(f"model_id_{username}", id, of_env.getattr("DAY_SECONDS"))

            return id

    except Exception as E:
        log.traceback_(traceback.format_exc())
        raise E
