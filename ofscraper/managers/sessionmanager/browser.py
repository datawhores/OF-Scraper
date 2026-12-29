"""What a browser sends OnlyFans, and what it doesn't (#945).

The API's own headers go to the API only: a browser asks the file hosts
(cdn2.onlyfans.com) for a photo or video without them.

BROWSER_HEADERS (OFSC_BROWSER_HEADERS, off by default) adds the headers Chrome,
Edge or Firefox send over HTTP/1.1, as most requests here are. Taken from
captures of Edge 156 to 159 and a local recording of Edge 159 and Firefox 162,
on Windows. Left out on purpose:
- priority for Chrome and Edge: they send it over HTTP/2 and 3 only
- accept-encoding: the client only names what it can unpack
- x-client-tick: seconds since the mouse or keyboard was used; there is none
- x-hash: what OnlyFans uses it for isn't known
"""

import logging
import re
from urllib.parse import urlsplit

import ofscraper.utils.of_env.of_env as of_env

log = logging.getLogger("shared")

API_HEADERS = frozenset({"app-token", "user-id", "x-bc", "sign", "time"})
REVISION = "x-of-rev"
_REVISION_RE = re.compile(r"\d{8,14}-[0-9a-fA-F]{6,40}", re.ASCII)

_PHOTO = "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8"
_FIREFOX_PHOTO = "image/avif,image/jxl,image/webp,image/png,image/svg+xml,image/*;q=0.8,*/*;q=0.5"
_FIREFOX_VIDEO = "video/webm,video/ogg,video/*;q=0.9,application/ogg;q=0.7,audio/*;q=0.6,*/*;q=0.5"
_VIDEOS = (".mp4", ".m4v", ".mov", ".webm", ".mp3", ".m4a")
# what Chromium's GetGreasedUserAgentBrandVersion makes sec-ch-ua from
_GREASE = " (:-./);=?_"
_GREASE_VERSIONS = ("8", "99", "24")
_ORDERS = ((0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0))

# the site's version, as OnlyFans' last API reply gave it
_revision = None
_warned = set()


def is_file_host(url):
    """True for a host under onlyfans.com. The API is on onlyfans.com itself."""
    try:
        host = urlsplit(str(url)).hostname or ""
    except ValueError:
        return False
    return host.rstrip(".").endswith(".onlyfans.com")


def _is_api(url):
    try:
        parts = urlsplit(str(url))
        return parts.hostname == "onlyfans.com" and parts.path.startswith("/api2/")
    except ValueError:
        return False


def remember_revision(url, headers):
    """Keep the site version an API reply names, for the next requests."""
    global _revision
    value = headers.get(REVISION)
    if (
        isinstance(value, str)
        and _REVISION_RE.fullmatch(value)
        and _is_api(url)
    ):
        _revision = value


def _brands(user_agent):
    """sec-ch-ua for a Chrome or Edge user agent, else None. Another
    Chromium browser that names itself (Opera) has a brand of its own."""
    found = re.search(r" Chrome/(\d+)[\d.]*( Mobile)? Safari/[\d.]+(?: Edg/(\d+)[\d.]*)?$", user_agent)
    if not found:
        return None
    seed = int(found[1])
    brand = ("Microsoft Edge", found[3]) if found[3] else ("Google Chrome", found[1])
    grease = f"Not{_GREASE[seed % 11]}A{_GREASE[(seed + 1) % 11]}Brand"
    placed = [None] * 3
    items = ((grease, _GREASE_VERSIONS[seed % 3]), ("Chromium", found[1]), brand)
    for place, item in zip(_ORDERS[seed % 6], items):
        placed[place] = item
    return ", ".join(f'"{name}";v="{version}"' for name, version in placed)


def _is_firefox(user_agent):
    """Firefox on a computer; Firefox for Android wasn't recorded."""
    return "Android" not in user_agent and bool(
        re.search(r"; rv:[\d.]+\) Gecko/\d+ Firefox/[\d.]+$", user_agent)
    )


def _platform(user_agent):
    for text, name in (
        ("Windows NT", "Windows"), ("Android", "Android"), ("CrOS", "Chrome OS"),
        ("Macintosh", "macOS"), ("Linux", "Linux"),
    ):
        if text in user_agent:
            return name
    return None


def headers_for(url, user_agent, method="get"):
    """The headers a browser would add to this request, or {} when
    BROWSER_HEADERS is off or the user agent is another browser's."""
    if not of_env.getattr("BROWSER_HEADERS"):
        return {}
    api, files = _is_api(url), is_file_host(url)
    if not api and not files:
        return {}
    user_agent = user_agent or ""
    firefox = _is_firefox(user_agent)
    brands, platform = _brands(user_agent), _platform(user_agent)
    if not firefox and not (brands and platform):
        if "agent" not in _warned:
            _warned.add("agent")
            log.warning(
                "OFSC_BROWSER_HEADERS isn't used: it only knows the headers of Chrome, Edge"
                " and Firefox, and the user agent in auth.json is another browser's"
            )
        return {}
    headers = {
        "accept-language": of_env.getattr("BROWSER_LANGUAGE"),
        "referer": "https://onlyfans.com/",
    }
    if not firefox:
        headers.update({
            "sec-ch-ua": brands,
            "sec-ch-ua-mobile": "?1" if " Mobile " in user_agent else "?0",
            "sec-ch-ua-platform": f'"{platform}"',
        })
    path = urlsplit(str(url)).path.lower()
    if api:
        fetch = ("same-origin", "cors", "empty")
        if _revision:
            headers[REVISION] = _revision
        if method.lower() not in ("get", "head"):
            headers["origin"] = "https://onlyfans.com"
    elif "/dash/" in path or path.endswith((".mpd", ".m3u8")):
        # the player's own requests for a protected video
        fetch = ("same-site", "cors", "empty")
        headers.update({"accept": "*/*", "origin": "https://onlyfans.com"})
    elif path.endswith(_VIDEOS):
        fetch = ("same-site", "no-cors", "video")
        headers.update({"accept": _FIREFOX_VIDEO, "priority": "u=4"} if firefox else {"accept": "*/*"})
    else:
        fetch = ("same-site", "no-cors", "image")
        headers.update({"accept": _FIREFOX_PHOTO, "priority": "u=4, i"} if firefox else {"accept": _PHOTO})
    headers.update(zip(("sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest"), fetch))
    return headers


def outdated(user_agent, today):
    """"Chrome 120" when the user agent's Chrome or Firefox is too old, else
    None. Both ship a new version roughly every four weeks; Chrome allows ~13
    months (14 releases) and Firefox allows ~16.5 months (18 releases) so
    supported Firefox ESR branches (which don't tag themselves in the UA and
    stay current for ~15 months including overlap) aren't flagged."""
    from datetime import date

    for name, pattern, version, day, max_behind in (
        ("Chrome", r"\bChrome/(\d+)", 120, date(2023, 12, 5), 14),
        ("Firefox", r"\bFirefox/(\d+)", 121, date(2023, 12, 19), 18),
    ):
        found = re.search(pattern, user_agent or "")
        if found:
            newest = version + (today - day).days // 28
            return f"{name} {found[1]}" if int(found[1]) < newest - max_behind else None
    return None
