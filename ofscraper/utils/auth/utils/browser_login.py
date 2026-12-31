"""Log in to OnlyFans or Fansly in a window of an installed browser, and read the login.

The browser gets a profile of its own that is deleted afterwards, so the user's
normal one isn't touched and no second copy of the login stays behind.

- **Chromium browsers** are asked over their DevTools port, which only this
  computer can reach: recent versions encrypt their cookie file for themselves.
  The login is read while the window is open, and the last one is used.
- **Firefox** keeps its cookies and storage in plain SQLite files, which are read
  after the window closes. Its debugging port isn't used, as it makes the
  browser tell sites that it's automated.
- **Safari** can't use a profile of its own, so this opens a window with
  Safari's engine instead: see ``safari_window.py``.

The user closes the window: OnlyFans can ask for an age or ID check after the
login, so having a login doesn't mean the user is done.

OnlyFans' login is in its cookies plus x-bc in localStorage; Fansly's is only
the session in localStorage, so a Fansly page is asked each time it's looked at.
"""

import asyncio
import contextlib
import dataclasses
import http.server
import itertools
import json
import logging
import os
import pathlib
import plistlib
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

import aiohttp
import psutil

from ofscraper.utils.auth import data as auth_data
from ofscraper.utils.auth import site_rule
from ofscraper.utils.auth.utils import safari_window
from ofscraper.utils.context.run_async import run
from ofscraper.vendor import browser_cookie3

log = logging.getLogger("shared")

CHOICE = "Log In With "  # the auth menu's entry, followed by the browser's name
SITE = "https://onlyfans.com/"
TOKEN = "bcTokenSha"  # the site's name for x-bc in its localStorage
START_TIMEOUT = 30
PROFILE = "ofscraper-login-"  # how the name of a login's temporary folder starts
CLOSE_TIMEOUT = 10
_sleep = time.sleep
_run = subprocess.run  # starts Firefox and the Safari window; tests replace it
_async_sleep = asyncio.sleep

# name: (Windows program, macOS app, Linux commands)
CHROMIUM = {
    "Chrome": ("chrome.exe", "Google Chrome", ("google-chrome", "google-chrome-stable")),
    "Edge": ("msedge.exe", "Microsoft Edge", ("microsoft-edge", "microsoft-edge-stable")),
    "Brave": ("brave.exe", "Brave Browser", ("brave-browser", "brave")),
    "Vivaldi": ("vivaldi.exe", "Vivaldi", ("vivaldi", "vivaldi-stable")),
    "Chromium": ("chromium.exe", "Chromium", ("chromium", "chromium-browser")),
}
FIREFOX = {
    "Firefox": ("firefox.exe", "Firefox", ("firefox",)),
    "LibreWolf": ("librewolf.exe", "LibreWolf", ("librewolf",)),
}
SAFARI = "/Applications/Safari.app"
# no welcome pages or default browser question in front of the site
FIREFOX_PREFS = """\
user_pref("browser.aboutwelcome.enabled", false);
user_pref("browser.shell.checkDefaultBrowser", false);
user_pref("datareporting.policy.dataSubmissionPolicyBypassNotification", true);
user_pref("datareporting.policy.firstRunURL", "");
user_pref("termsofuse.bypassNotification", true);
"""


SCRIPTS = "[...document.scripts].map((s) => s.src).join(' ')"
CLOSED = "The window was closed before you were logged in."


class LoginError(Exception):
    """The login couldn't be read; the message says why."""


@dataclasses.dataclass(frozen=True)
class Site:
    name: str
    url: str
    token_key: str  # the name of what's read from the site's localStorage
    login: object  # (cookies, token, user agent) -> the auth.json values, or None
    cookie_login: bool  # whether the cookies say when someone is logged in
    keeps_rule: bool  # whether the site's signing rule is read from its scripts

    @property
    def host(self) -> str:
        return self.url.split("/")[2]


def _fansly_auth(cookies: dict, session, user_agent):
    """Fansly's ``fansly_auth.json`` values from its session in localStorage, or None."""
    from ofscraper.sites.fansly import auth as fansly_auth

    try:
        found = json.loads(session or "null")
    except ValueError:
        return None
    token = found.get("token") if isinstance(found, dict) else None
    if not (isinstance(token, str) and fansly_auth._token_usable(token) and user_agent):
        return None
    return {"authorization_token": token, "user_agent": user_agent}


def installed() -> dict:
    """{name: path} of the browsers that can be used. None without a screen."""
    if sys.platform not in ("win32", "darwin") and not (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        return {}
    found = {name: _find(*where) for name, where in {**CHROMIUM, **FIREFOX}.items()}
    if sys.platform == "darwin" and os.path.isdir(SAFARI):
        found["Safari"] = SAFARI
    return {name: path for name, path in found.items() if path}


def _find(windows, mac, linux):
    if sys.platform == "win32":
        import winreg

        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            with contextlib.suppress(OSError):
                path = winreg.QueryValue(
                    root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{windows}"
                ).strip('"')
                if os.path.isfile(path):
                    return path
        return None
    if sys.platform == "darwin":
        for folder in ("/Applications", os.path.expanduser("~/Applications")):
            programs = pathlib.Path(folder, f"{mac}.app", "Contents", "MacOS")
            for program in (programs / mac, programs / mac.lower()):
                if program.is_file():
                    return str(program)
        return None
    return next(filter(None, map(shutil.which, linux)), None)


def log_in(name: str, path: str, site: Site | None = None) -> dict:
    """Open the browser, wait for the user to log in to ``site`` (OnlyFans
    by default), and return the auth file's values. Raises ``LoginError``
    when there are none to read.

    OnlyFans' signing rule is saved along the way, as only a browser gets it."""
    site = site or ONLYFANS
    _delete_leftovers()
    page = []  # text that names the scripts of the site's page
    auth = _log_in(name, path, page, site)
    if site.keeps_rule:
        site_rule.keep("\n".join(page))
    return auth


def _log_in(name, path, page, site):
    if name == "Safari":
        return _safari(path, page, site)
    # the full path: a browser that restarts itself can name it that way (see _using)
    profile = os.path.realpath(tempfile.mkdtemp(prefix=PROFILE))
    try:
        if name in FIREFOX:
            return _firefox(path, pathlib.Path(profile), page, site)
        return _chromium(path, profile, page, site)
    finally:
        _end(profile)
        _delete(profile, site)


def _delete_leftovers():
    """Delete the profiles of logins that were cut off, such as by closing
    the terminal. A recent one may belong to a login that's just starting."""
    for profile in pathlib.Path(tempfile.gettempdir()).resolve().glob(f"{PROFILE}*"):
        with contextlib.suppress(OSError):
            if time.time() - profile.stat().st_mtime > 600 and not _using(profile):
                shutil.rmtree(profile, ignore_errors=True)


def _using(profile) -> list:
    """The programs started with this profile. The one started here isn't
    enough to go by: a browser with an update waiting restarts itself."""
    return [
        p for p in psutil.process_iter(["cmdline"])
        if any(str(profile) in part for part in p.info["cmdline"] or ())
    ]


def _in_use(profile) -> bool:
    if _using(profile):
        return True
    _sleep(1)  # it may be between the two
    return bool(_using(profile))


def _end(profile):
    """Give the browser a moment to close, then end it."""
    for end in (None, "terminate", "kill"):
        for program in _using(profile) if end else ():
            with contextlib.suppress(psutil.Error):
                getattr(program, end)()
        for _ in range(CLOSE_TIMEOUT):
            if not _using(profile):
                return
            _sleep(1)


def _delete(profile, site):
    """Delete the profile, which holds the login. The browser can keep files
    in use for a moment after its window closes, so this is tried for a while."""
    for _ in range(CLOSE_TIMEOUT * 4):
        shutil.rmtree(profile, ignore_errors=True)
        if not os.path.exists(profile):
            return
        _sleep(0.25)
    log.warning(f"Delete this folder yourself, as it may hold your {site.name} login: {profile}")


def _auth(cookies: dict, token, user_agent):
    """The ``auth.json`` values, or None while not logged in."""
    user = cookies.get("auth_id") or ""
    if not (user.isdecimal() and int(user) and cookies.get("sess") and token and user_agent):
        return None
    data = {
        "sess": cookies["sess"],
        "auth_id": user,
        "auth_uid": cookies.get(f"auth_uid_{user}", ""),
        "user_agent": user_agent,
        "x-bc": token,
    }
    extra = auth_data.extra_cookies(cookies)
    if extra:
        data["cookies"] = extra
    return data


ONLYFANS = Site("OnlyFans", SITE, TOKEN, _auth, cookie_login=True, keeps_rule=True)
FANSLY = Site(
    "Fansly", "https://fansly.com/", "session_active_session", _fansly_auth,
    cookie_login=False, keeps_rule=False,
)


# ------------------------------------------------------------------ Chromium

def _free_port() -> int:
    # a number of our own: with port 0 the browser tells sites it's automated
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


_call_ids = itertools.count(1)


async def _call(ws, method, **params):
    """One DevTools call's result. Each has its own number, so the late
    answer to one that was given up isn't taken for the next one's."""
    number = next(_call_ids)
    await ws.send_json({"id": number, "method": method, "params": params})
    async with asyncio.timeout(CLOSE_TIMEOUT):
        while True:
            answer = await ws.receive_json()
            if answer.get("id") == number:
                return answer.get("result") or {}


async def _tabs(http, base) -> list:
    async with http.get(f"{base}/json/list") as r:
        return [page for page in await r.json() if page.get("type") == "page"]


async def _read_page(http, base, scripts, site):
    """(token, user agent) from an open tab of the site, or Nones. Its scripts go in ``scripts``."""
    for page in await _tabs(http, base):
        if not page.get("url", "").startswith(site.url):
            continue
        # the scripts are only wanted for OnlyFans' rule; a Fansly page is asked every second
        listed = SCRIPTS if site.keeps_rule else '""'
        async with http.ws_connect(page["webSocketDebuggerUrl"]) as ws:
            said = await _call(
                ws, "Runtime.evaluate",
                expression=f"JSON.stringify([localStorage.getItem('{site.token_key}'), navigator.userAgent, {listed}])",
            )
        token, agent, found = json.loads((said.get("result") or {}).get("value") or '[null, null, ""]')
        scripts.append(found)
        return token, agent
    return None, None


@run
async def _chromium(path, profile, page, site):
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    browser = subprocess.Popen(
        [path, f"--user-data-dir={profile}", f"--remote-debugging-port={port}",
         "--no-first-run", "--no-default-browser-check", site.url],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        # trust_env stays off: a proxy must not get a request for this computer
        async with aiohttp.ClientSession() as http:
            address = await _devtools(http, base, profile)
            login = None  # the last one read
            opened = False  # whether its window has been seen
            async with http.ws_connect(address) as ws:
                while True:
                    try:
                        jar = (await _call(ws, "Storage.getCookies")).get("cookies") or ()
                        now = time.time()
                        cookies = {
                            c["name"]: c["value"] for c in jar
                            if (
                                auth_data.is_onlyfans_cookie_domain(c.get("domain"))
                                if site.host == "onlyfans.com"
                                else (c.get("domain") or "").strip().lstrip(".").lower() == site.host
                            )
                            and not (
                                isinstance(c.get("expires"), (int, float))
                                and c["expires"] > 0
                                and c["expires"] <= now
                            )
                        }
                        if not site.cookie_login:
                            # the login is only in the page: the last one read is kept
                            login = site.login(cookies, *await _read_page(http, base, page, site)) or login
                        # the page is only asked once, when the cookies say someone is
                        # logged in; 2FA and age checks can still change the cookies
                        elif login:
                            login = site.login(cookies, login["x-bc"], login["user_agent"]) or login
                        elif cookies.get("auth_id"):
                            login = site.login(cookies, *await _read_page(http, base, page, site))
                        # on a Mac the browser goes on without a window
                        tabs = await _tabs(http, base)
                        opened = opened or bool(tabs)
                        if opened and not tabs:
                            await _call(ws, "Browser.close")
                            break
                    except (aiohttp.ClientError, TypeError, TimeoutError, OSError) as e:
                        # a page that is loading or closing
                        log.debug(f"browser login: {type(e).__name__}")
                        if ws.closed or not await asyncio.to_thread(_in_use, profile):
                            break
                    await _async_sleep(1)
        if login:
            return login
        raise LoginError(CLOSED)
    finally:
        await asyncio.to_thread(_end, profile)
        try:
            browser.wait(CLOSE_TIMEOUT)
        except subprocess.TimeoutExpired:
            browser.kill()
            browser.wait()


async def _devtools(http, base, profile) -> str:
    """The browser's DevTools address, once it has started."""
    # by the clock: on Windows each refused connection takes 2 seconds
    end = time.monotonic() + START_TIMEOUT
    while time.monotonic() < end:
        if not await asyncio.to_thread(_in_use, profile):
            break
        with contextlib.suppress(aiohttp.ClientError, OSError):
            async with http.get(f"{base}/json/version") as r:
                return (await r.json())["webSocketDebuggerUrl"]
        await _async_sleep(0.25)
    raise LoginError("The browser didn't start in a way OF-Scraper can read.")


# ------------------------------------------------------------------ Firefox

@contextlib.contextmanager
def _doorway(seen: list, site):
    """The address of a page on this computer that notes the browser's user
    agent and sends it on to the site."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("User-Agent"))
            self.send_response(302)
            self.send_header("Location", site.url)
            self.end_headers()

        def log_message(self, *args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/"
        finally:
            server.shutdown()
            thread.join()


# Whether any of the given processes has a window, or asks them to quit. The strips
# and the 500x500 square that Firefox keeps after its last window aren't one
WINDOWS = """
ObjC.import("AppKit");
function run([action, ...pids]) {
  if (action === "quit") {
    for (const pid of pids) $.NSRunningApplication.runningApplicationWithProcessIdentifier(Number(pid)).terminate;
    return "";
  }
  const all = ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo($.kCGWindowListOptionAll, 0)));
  return String(all.some((w) => {
    const { Width, Height } = w.kCGWindowBounds;
    return pids.includes(String(w.kCGWindowOwnerPID)) && w.kCGWindowLayer === 0
      && Height >= 100 && !(Width === 500 && Height === 500);
  }));
}
"""


def _windows(action, profile) -> str:
    pids = [str(p.pid) for p in _using(profile)]
    return subprocess.Popen(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", WINDOWS, action, *pids],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
    ).communicate()[0].strip()


@contextlib.contextmanager
def _quit_when_closed(profile):
    """On a Mac a browser keeps running after its last window is closed, so
    ask this one to quit then. Its cookies are saved as it quits."""
    done = threading.Event()

    def watch():
        opened, gone = False, 0
        while gone < 2:
            if done.wait(1):
                return
            now = _windows("look", profile)
            opened = opened or now == "true"
            gone = gone + 1 if opened and now == "false" else 0
        _windows("quit", profile)

    thread = threading.Thread(target=watch, daemon=True)
    if sys.platform == "darwin":
        thread.start()
    try:
        yield
    finally:
        done.set()
        if thread.is_alive():
            thread.join()


def _firefox(path, profile: pathlib.Path, page, site):
    (profile / "user.js").write_text(FIREFOX_PREFS, encoding="utf-8")
    seen = []
    with _doorway(seen, site) as address, _quit_when_closed(profile):
        _run(
            [path, "-new-instance", "-profile", str(profile), address],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        # on Windows that returns while the window is still open
        while _in_use(profile):
            _sleep(0.5)
    auth = site.login(
        _firefox_cookies(profile, site), _firefox_token(profile, site), seen[0] if seen else None
    )
    if not auth:
        raise LoginError(CLOSED)
    if site.keeps_rule:
        page.append(_firefox_scripts(profile))
    return auth


def _firefox_scripts(profile) -> str:
    """The addresses in Firefox's cache, each kept as plain text with its file."""
    found = []
    for file in profile.glob("cache2/entries/*"):
        with contextlib.suppress(OSError):
            found += re.findall(rb"https://[\w./-]+\.js", file.read_bytes())
    return " ".join(address.decode() for address in found)


def _firefox_cookies(profile, site) -> dict:
    file = profile / "cookies.sqlite"
    if not file.is_file():
        return {}
    jar = browser_cookie3.firefox(cookie_file=str(file), domain_name=site.host)
    if site.host == "onlyfans.com":
        return auth_data.cookies_from_jar(jar)
    return {c.name: c.value for c in jar}


def _firefox_token(profile, site):
    """The site's value from its localStorage; None when it isn't there.
    Firefox stores values as UTF-16 (conversion_type 0) or UTF-8 (1), and
    compresses values that get smaller by it (compression_type 1, Snappy):
    OnlyFans' random token doesn't, Fansly's JSON session does."""
    file = profile / "storage" / "default" / f"https+++{site.host}" / "ls" / "data.sqlite"
    if not file.is_file():
        return None
    with contextlib.closing(sqlite3.connect(file)) as db:
        row = db.execute(
            "SELECT conversion_type, compression_type, value FROM data WHERE key = ?",
            (site.token_key,),
        ).fetchone()
    if row is None or row[0] not in (0, 1) or row[1] not in (0, 1) or row[2] is None:
        return None
    conversion, compression, raw = row
    if isinstance(raw, str):
        return raw if compression == 0 else None
    value = _unsnappy(raw) if compression else raw
    encoding = "utf-8" if conversion else ("utf-16-le" if sys.byteorder == "little" else "utf-16-be")
    return value.decode(encoding)


def _unsnappy(data: bytes) -> bytes:
    """A block of raw Snappy data, unpacked (the format: google/snappy's
    format_description.txt). Raises ValueError when it isn't one."""
    size = shift = at = 0
    out = bytearray()
    try:
        while True:  # the unpacked length, 7 bits a byte
            byte = data[at]
            at += 1
            size |= (byte & 0x7F) << shift
            shift += 7
            if byte < 0x80:
                break
        while at < len(data):
            tag, kind = data[at], data[at] & 3
            at += 1
            if kind == 0:  # bytes as they are
                length = tag >> 2
                if length >= 60:
                    extra = length - 59
                    if at + extra > len(data):
                        raise ValueError("cut short")
                    length = int.from_bytes(data[at : at + extra], "little")
                    at += extra
                if at + length + 1 > len(data):
                    raise ValueError("cut short")
                out += data[at : at + length + 1]
                at += length + 1
                continue
            if kind == 1:  # a copy of earlier bytes, at an 11-bit offset
                length, offset = ((tag >> 2) & 7) + 4, ((tag >> 5) << 8) | data[at]
                at += 1
            else:  # at a 2- or 4-byte offset
                width = 2 if kind == 2 else 4
                if at + width > len(data):
                    raise ValueError("cut short")
                length, offset = (tag >> 2) + 1, int.from_bytes(data[at : at + width], "little")
                at += width
            if not 0 < offset <= len(out):
                raise ValueError("a copy from before the start")
            for _ in range(length):  # one at a time: a copy can overlap itself
                out.append(out[-offset])
    except IndexError:
        raise ValueError("cut short") from None
    if len(out) != size:
        raise ValueError("the wrong length")
    return bytes(out)


# ------------------------------------------------------------------- Safari

def _safari(path, page, site):
    info = plistlib.loads(pathlib.Path(path, "Contents", "Info.plist").read_bytes())
    window = _run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-", site.url, site.token_key,
         info["CFBundleShortVersionString"], site.name],
        input=safari_window.SCRIPT.replace("PAGE_SCRIPTS", SCRIPTS), capture_output=True, encoding="utf-8", check=False,
    )
    if window.returncode:
        log.debug(f"Safari login window: {window.stderr.strip()}")
        raise LoginError("macOS couldn't show the login window.")
    found = json.loads(window.stdout)
    auth = site.login(found["cookies"], found["token"], found["agent"])
    if not auth:
        raise LoginError(CLOSED)
    page.append(found["scripts"])
    return auth
