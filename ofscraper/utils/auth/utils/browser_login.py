"""Log in to OnlyFans in a window of an installed browser, and read the login.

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
"""

import asyncio
import contextlib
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


def log_in(name: str, path: str) -> dict:
    """Open the browser, wait for the user to log in, and return the
    ``auth.json`` values. Raises ``LoginError`` when there are none to read.

    The site's signing rule is saved along the way, as only a browser gets it."""
    _delete_leftovers()
    page = []  # text that names the scripts of the site's page
    auth = _log_in(name, path, page)
    site_rule.keep("\n".join(page))
    return auth


def _log_in(name, path, page):
    if name == "Safari":
        return _safari(path, page)
    # the full path: a browser that restarts itself can name it that way (see _using)
    profile = os.path.realpath(tempfile.mkdtemp(prefix=PROFILE))
    try:
        if name in FIREFOX:
            return _firefox(path, pathlib.Path(profile), page)
        return _chromium(path, profile, page)
    finally:
        _end(profile)
        _delete(profile)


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


def _delete(profile):
    """Delete the profile, which holds the login. The browser can keep files
    in use for a moment after its window closes, so this is tried for a while."""
    for _ in range(CLOSE_TIMEOUT * 4):
        shutil.rmtree(profile, ignore_errors=True)
        if not os.path.exists(profile):
            return
        _sleep(0.25)
    log.warning(f"Delete this folder yourself, as it may hold your OnlyFans login: {profile}")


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


async def _read_page(http, base, scripts):
    """(x-bc, user agent) from an open OnlyFans tab, or Nones. Its scripts go in ``scripts``."""
    for page in await _tabs(http, base):
        if not page.get("url", "").startswith(SITE):
            continue
        async with http.ws_connect(page["webSocketDebuggerUrl"]) as ws:
            said = await _call(
                ws, "Runtime.evaluate",
                expression=f"JSON.stringify([localStorage.getItem('{TOKEN}'), navigator.userAgent, {SCRIPTS}])",
            )
        token, agent, found = json.loads((said.get("result") or {}).get("value") or '[null, null, ""]')
        scripts.append(found)
        return token, agent
    return None, None


@run
async def _chromium(path, profile, page):
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    browser = subprocess.Popen(
        [path, f"--user-data-dir={profile}", f"--remote-debugging-port={port}",
         "--no-first-run", "--no-default-browser-check", SITE],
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
                            if auth_data.is_onlyfans_cookie_domain(c.get("domain"))
                            and not (
                                isinstance(c.get("expires"), (int, float))
                                and c["expires"] > 0
                                and c["expires"] <= now
                            )
                        }
                        # the page is only asked once, when the cookies say someone is
                        # logged in; 2FA and age checks can still change the cookies
                        if login:
                            login = _auth(cookies, login["x-bc"], login["user_agent"]) or login
                        elif cookies.get("auth_id"):
                            login = _auth(cookies, *await _read_page(http, base, page))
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
    for _ in range(START_TIMEOUT * 4):
        if not await asyncio.to_thread(_in_use, profile):
            break
        with contextlib.suppress(aiohttp.ClientError, OSError):
            async with http.get(f"{base}/json/version") as r:
                return (await r.json())["webSocketDebuggerUrl"]
        await _async_sleep(0.25)
    raise LoginError("The browser didn't start in a way OF-Scraper can read.")


# ------------------------------------------------------------------ Firefox

@contextlib.contextmanager
def _doorway(seen: list):
    """The address of a page on this computer that notes the browser's user
    agent and sends it on to OnlyFans."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("User-Agent"))
            self.send_response(302)
            self.send_header("Location", SITE)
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


def _firefox(path, profile: pathlib.Path, page):
    (profile / "user.js").write_text(FIREFOX_PREFS, encoding="utf-8")
    seen = []
    with _doorway(seen) as address, _quit_when_closed(profile):
        subprocess.run(
            [path, "-new-instance", "-profile", str(profile), address],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        # on Windows that returns while the window is still open
        while _in_use(profile):
            _sleep(0.5)
    auth = _auth(_firefox_cookies(profile), _firefox_token(profile), seen[0] if seen else None)
    if not auth:
        raise LoginError(CLOSED)
    page.append(_firefox_scripts(profile))
    return auth


def _firefox_scripts(profile) -> str:
    """The addresses in Firefox's cache, each kept as plain text with its file."""
    found = []
    for file in profile.glob("cache2/entries/*"):
        with contextlib.suppress(OSError):
            found += re.findall(rb"https://[\w./-]+\.js", file.read_bytes())
    return " ".join(address.decode() for address in found)


def _firefox_cookies(profile) -> dict:
    file = profile / "cookies.sqlite"
    if not file.is_file():
        return {}
    jar = browser_cookie3.firefox(cookie_file=str(file), domain_name="onlyfans.com")
    return auth_data.cookies_from_jar(jar)


def _firefox_token(profile):
    """x-bc from the site's localStorage; None when it isn't there. Firefox
    compresses values that get smaller by it, which a random token doesn't."""
    file = profile / "storage" / "default" / "https+++onlyfans.com" / "ls" / "data.sqlite"
    if not file.is_file():
        return None
    with contextlib.closing(sqlite3.connect(file)) as db:
        row = db.execute(
            "SELECT value FROM data WHERE key = ? AND compression_type = 0", (TOKEN,)
        ).fetchone()
    if row is None:
        return None
    return row[0].decode() if isinstance(row[0], bytes) else row[0]


# ------------------------------------------------------------------- Safari

def _safari(path, page):
    info = plistlib.loads(pathlib.Path(path, "Contents", "Info.plist").read_bytes())
    window = subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-", SITE, TOKEN, info["CFBundleShortVersionString"]],
        input=safari_window.SCRIPT.replace("PAGE_SCRIPTS", SCRIPTS), capture_output=True, encoding="utf-8", check=False,
    )
    if window.returncode:
        log.debug(f"Safari login window: {window.stderr.strip()}")
        raise LoginError("macOS couldn't show the login window.")
    found = json.loads(window.stdout)
    auth = _auth(found["cookies"], found["token"], found["agent"])
    if not auth:
        raise LoginError(CLOSED)
    page.append(found["scripts"])
    return auth
