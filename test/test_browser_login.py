"""Logging in through a window of an installed browser.

No browser is started: the Chromium one is a small DevTools stand-in on
localhost, and Firefox is a profile folder written the way Firefox writes it.
"""

import asyncio
import contextlib
import http.server
import json
import os
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from types import SimpleNamespace

import pytest
from aiohttp import web

import ofscraper.main.open.load  # noqa: F401  (imported first: see conftest)
import ofscraper.prompts.prompt_groups.auth as auth_prompts
import ofscraper.utils.auth.make as make
from ofscraper.utils.auth.utils import browser_login, prompt

TOKEN = "3f9a0c5be1d27846ff0b9c1a7d5e2f4860b3c9d1"
AGENT = "Mozilla/5.0 (Test) Browser/1.0"
LOGIN = {"sess": "s3", "auth_id": "77", "auth_uid": "two", "user_agent": AGENT, "x-bc": TOKEN}
COOKIES = {"sess": "s3", "auth_id": "77", "auth_uid_77": "two", "auth_uid_5": "someone else's"}
SIGNER = "https://static2.onlyfans.com/static/prod/f/1-a/2313.js"


@pytest.fixture(autouse=True)
def kept(monkeypatch):
    """The texts a rule would be read from (site_rule.py)."""
    texts = []
    monkeypatch.setattr(browser_login.site_rule, "keep", texts.append)
    return texts


def named(texts):
    return [url for text in texts for url in browser_login.site_rule.script_urls(text)]


@pytest.mark.parametrize("change", [{"auth_id": ""}, {"auth_id": "0"}, {"auth_id": "x"}, {"sess": ""}])
def test_cookies_of_a_visitor_arent_a_login(change):
    assert browser_login._auth(COOKIES, TOKEN, AGENT) == LOGIN
    assert browser_login._auth({**COOKIES, **change}, TOKEN, AGENT) is None
    assert browser_login._auth(COOKIES, None, AGENT) is None


# ------------------------------------------------------------------ Chromium

@pytest.fixture(autouse=True)
def _no_global_temp_scan(request, monkeypatch):
    """Skip scanning the system temp folder with psutil.process_iter except in
    the test that verifies leftover profile cleanup in its own tmp_path."""
    if request.function.__name__ != "test_a_profile_left_by_a_login_that_was_cut_off_is_deleted":
        monkeypatch.setattr(browser_login, "_delete_leftovers", lambda: None)


class Chromium:
    """Popen's stand-in: a browser that is logged in from the third look on.
    At the fifth, an age check has given it a new session, and at the sixth
    the user closes the window: the whole browser, or (as on a Mac) only its
    last tab."""

    page_url = "https://onlyfans.com/"

    def __init__(self, args, logs_in=True, quits=True, **_):
        self.args, self.logs_in, self.quits = args, logs_in, quits
        self.tabs = True
        self.port = int(next(a for a in args if a.startswith("--remote-debugging-port=")).split("=")[1])
        self.looks, self.closed = 0, threading.Event()
        self.ready = threading.Event()
        self._sockets = set()
        self.thread = threading.Thread(target=lambda: asyncio.run(self.serve()))
        self.thread.start()
        self.ready.wait(timeout=5)

    def poll(self):
        return 0 if self.closed.is_set() else None

    def wait(self, timeout=None):
        self.closed.set()
        self.thread.join()

    terminate = wait

    async def serve(self):
        base = f"127.0.0.1:{self.port}"

        async def version(_):
            return web.json_response({"webSocketDebuggerUrl": f"ws://{base}/browser"})

        async def pages(_):
            if not self.tabs:
                return web.json_response([{"type": "service_worker", "url": "https://onlyfans.com/sw.js"}])
            return web.json_response([
                {"type": "page", "url": "https://example.com/", "webSocketDebuggerUrl": f"ws://{base}/wrong"},
                {"type": "page", "url": self.page_url, "webSocketDebuggerUrl": f"ws://{base}/page"},
            ])

        async def devtools(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            self._sockets.add(ws)
            try:
                async for frame in ws:
                    call = json.loads(frame.data)
                    await ws.send_json({"method": "Some.event"})  # events come in between answers
                    await ws.send_json({"id": call["id"], "result": self.answer(request.path, call["method"])})
                    if self.closed.is_set():
                        break
            finally:
                self._sockets.discard(ws)
            return ws

        app = web.Application()
        app.router.add_get("/json/version", version)
        app.router.add_get("/json/list", pages)
        app.router.add_get("/{target}", devtools)
        runner = web.AppRunner(app, shutdown_timeout=0)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", self.port).start()
        self.ready.set()
        while not self.closed.is_set():
            await asyncio.sleep(0.005)
        for ws in list(self._sockets):
            with contextlib.suppress(Exception):
                await ws.close()
        await runner.cleanup()

    def answer(self, path, method):
        if method == "Browser.close":
            self.closed.set()
            return {}
        if method == "Runtime.evaluate":
            assert path == "/page"
            return {"result": {"value": json.dumps([TOKEN, AGENT, f"{SIGNER} https://x.example/a.js"])}}
        assert (path, method) == ("/browser", "Storage.getCookies")
        self.looks += 1
        if self.looks == 2 and not self.logs_in:
            self.tabs = False
            if self.quits:
                self.closed.set()
        if self.looks == 30:  # so that a wait without an end fails the test
            self.closed.set()
        if self.looks == 6:
            self.tabs = False
            if self.quits:
                self.closed.set()
        jar = COOKIES if self.logs_in and self.looks > 2 else {"sess": "visitor"}
        if self.logs_in and self.looks > 4:
            jar = {**COOKIES, "sess": "after the age check"}
        return {"cookies": [
            *({"name": k, "value": v, "domain": ".onlyfans.com"} for k, v in jar.items()),
            {"name": "auth_id", "value": "999", "domain": ".example.com"},
        ]}


@pytest.fixture
def chromium(monkeypatch):
    started = []

    def install(**options):
        def popen(args, **kwargs):
            started.append(Chromium(args, **options))
            return started[-1]

        monkeypatch.setattr(browser_login.subprocess, "Popen", popen)
        monkeypatch.setattr(
            browser_login, "_using", lambda profile: [b for b in started if not b.closed.is_set()], raising=False
        )
        monkeypatch.setattr(browser_login, "_sleep", lambda seconds: time.sleep(min(seconds, 0.05)))
        monkeypatch.setattr(browser_login, "_async_sleep", lambda seconds: asyncio.sleep(min(seconds, 0.005)))
        return started

    return install


@pytest.mark.parametrize("quits", [True, False], ids=["browser ends", "only its window closes"])
def test_a_chromium_window_stays_open_until_the_user_closes_it(chromium, kept, quits):
    """An age or ID check can come after the login, so the window isn't closed
    as soon as there's a login, and the last session is the one that's used."""
    started = chromium(quits=quits)
    assert browser_login.log_in("Chrome", "chrome") == {**LOGIN, "sess": "after the age check"}
    browser = started[0]
    assert browser.looks >= 6 and browser.closed.is_set()
    assert browser.port != 0  # 0 would tell the site it's automated
    profile = next(a for a in browser.args if a.startswith("--user-data-dir=")).split("=", 1)[1]
    assert not browser_login.pathlib.Path(profile).exists()
    assert named(kept) == [SIGNER]


def test_a_chromium_that_restarts_itself_is_still_read(chromium, monkeypatch):
    """It does that to finish an update: the program started here ends at once."""
    chromium()
    monkeypatch.setattr(Chromium, "poll", lambda self: 0)
    assert browser_login.log_in("Chrome", "chrome")["auth_id"] == LOGIN["auth_id"]


@pytest.mark.parametrize("quits", [True, False], ids=["browser ends", "only its window closes"])
def test_a_window_closed_early_says_so(chromium, quits):
    started = chromium(logs_in=False, quits=quits)
    with pytest.raises(browser_login.LoginError, match="before you were logged in"):
        browser_login.log_in("Edge", "edge")
    assert started[0].looks < 10, "it kept waiting after the window was closed"


def test_a_browser_that_never_answers_is_given_up_on_time(monkeypatch):
    """A refused connection is slow on Windows, so tries can't be counted."""
    class Http:
        @contextlib.asynccontextmanager
        async def get(self, url):
            await asyncio.sleep(0.2)
            raise OSError("refused")
            yield

    monkeypatch.setattr(browser_login, "_in_use", lambda profile: True)
    monkeypatch.setattr(browser_login, "START_TIMEOUT", 1)
    monkeypatch.setattr(browser_login, "_async_sleep", lambda seconds: asyncio.sleep(0.2))
    tries = []
    monkeypatch.setattr(Http, "get", lambda self, url, get=Http.get: tries.append(url) or get(self, url))
    began = time.monotonic()
    with pytest.raises(browser_login.LoginError, match="didn't start"):
        asyncio.run(browser_login._devtools(Http(), "http://127.0.0.1:1", "profile"))
    assert tries and time.monotonic() - began < 1.5


# ------------------------------------------------------------------ Firefox

def write_firefox_profile(profile, cookies=COOKIES):
    with contextlib.closing(sqlite3.connect(profile / "cookies.sqlite")) as db:
        db.execute("CREATE TABLE moz_cookies (host, path, isSecure, expiry, name, value, isHttpOnly)")
        db.executemany(
            "INSERT INTO moz_cookies VALUES ('.onlyfans.com', '/', 1, 32503680000, ?, ?, 1)", cookies.items()
        )
        db.commit()
    cache = profile / "cache2" / "entries"
    cache.mkdir(parents=True)
    (cache / "0A").write_bytes(b"\x1f\x8bpacked\0O^partitionKey=%28https%2Conlyfans.com%29,:" + SIGNER.encode() + b"\0\xff")
    storage = profile / "storage" / "default" / "https+++onlyfans.com" / "ls"
    storage.mkdir(parents=True)
    with contextlib.closing(sqlite3.connect(storage / "data.sqlite")) as db:
        db.execute("CREATE TABLE data (key, conversion_type, compression_type, value)")
        db.execute("INSERT INTO data VALUES ('bcTokenSha', 1, 0, ?)", (TOKEN.encode(),))
        db.commit()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


@pytest.mark.parametrize("logged_in", [True, False])
def test_firefox_is_read_after_its_window_closes(monkeypatch, kept, logged_in):
    monkeypatch.setattr(browser_login, "_sleep", lambda seconds: time.sleep(min(seconds, 0.05)))
    sent_to = []

    def browser(args, **_):
        profile = browser_login.pathlib.Path(args[args.index("-profile") + 1])
        assert (profile / "user.js").is_file()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
        try:
            opener.open(urllib.request.Request(args[-1], headers={"User-Agent": AGENT}), timeout=10)
        except urllib.error.HTTPError as e:
            sent_to.append(e.headers["Location"])
            e.close()
        write_firefox_profile(profile, COOKIES if logged_in else {"sess": "visitor"})

    monkeypatch.setattr(browser_login, "_run", browser)
    if logged_in:
        assert browser_login.log_in("Firefox", "firefox") == LOGIN
        assert named(kept) == [SIGNER]
    else:
        with pytest.raises(browser_login.LoginError):
            browser_login.log_in("Firefox", "firefox")
    assert sent_to == ["https://onlyfans.com/"]


@pytest.mark.slow
def test_a_firefox_that_restarts_itself_is_read_when_the_new_one_closes(monkeypatch):
    """A real program stands in for the one Firefox starts after an update."""
    children = []
    monkeypatch.setattr(browser_login, "_sleep", lambda seconds: time.sleep(min(seconds, 0.05)))

    def browser(args, **_):
        profile = args[args.index("-profile") + 1]
        script = "import sys, time, pathlib; time.sleep(0.4); pathlib.Path(sys.argv[1], 'closed').touch()"
        children.append(subprocess.Popen([sys.executable, "-c", script, profile]))

    def cookies(profile, site):
        assert (profile / "closed").exists(), "read while the window was open"
        return COOKIES

    monkeypatch.setattr(browser_login, "_run", browser)
    monkeypatch.setattr(browser_login, "_firefox_cookies", cookies)
    monkeypatch.setattr(browser_login, "_firefox_token", lambda profile, site: None)
    try:
        with pytest.raises(browser_login.LoginError):
            browser_login.log_in("Firefox", "firefox")
    finally:
        children[0].wait()


@pytest.mark.slow
@pytest.mark.skipif(
    sys.platform != "darwin" or "Firefox" not in browser_login.installed(),
    reason="opens a real Firefox, on a Mac",
)
def test_firefox_quits_on_a_mac_once_its_window_is_closed(monkeypatch):
    """There, closing the last window leaves the program running."""

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h1>made-up feed</h1><script>setTimeout(() => window.close(), 6000)</script>")

        def log_message(self, *args):
            pass

    prefs = browser_login.FIREFOX_PREFS + 'user_pref("dom.allow_scripts_to_close_windows", true);\n'
    monkeypatch.setattr(browser_login, "FIREFOX_PREFS", prefs)
    monkeypatch.setattr(browser_login, "_firefox_cookies", lambda profile, site: COOKIES)
    monkeypatch.setattr(browser_login, "_firefox_token", lambda profile, site: TOKEN)
    # so that a Firefox that stays open fails the test and doesn't hang it
    profiles, make_profile = [], browser_login.tempfile.mkdtemp
    monkeypatch.setattr(
        browser_login.tempfile, "mkdtemp", lambda **kw: profiles.append(make_profile(**kw)) or profiles[0]
    )
    left_open = threading.Event()
    end = threading.Timer(25, lambda: (left_open.set(), [p.terminate() for p in browser_login._using(profiles[0])]))
    end.start()
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        monkeypatch.setattr(browser_login, "ONLYFANS", browser_login.dataclasses.replace(browser_login.ONLYFANS, url=f"http://127.0.0.1:{server.server_port}/"))
        started = time.monotonic()
        try:
            login = browser_login.log_in("Firefox", browser_login.installed()["Firefox"])
        finally:
            end.cancel()
            server.shutdown()
    assert not left_open.is_set(), "Firefox was still running"
    assert time.monotonic() - started > 6, "it quit before its window was closed"
    assert "Firefox/" in login["user_agent"]


@pytest.mark.parametrize("holds", [2, None])
def test_a_profile_still_in_use_is_deleted_later_or_reported(monkeypatch, caplog, holds):
    """The browser can hold its files for a moment after its window closes."""
    real, tries, profiles = shutil.rmtree, [], []

    def rmtree(path, *args, **kwargs):
        tries.append(path)
        if holds and len(tries) > holds:
            real(path)

    def firefox(path, profile, page, site):
        profiles.append(profile)
        (profile / "cookies.sqlite").touch()
        return dict(LOGIN)

    monkeypatch.setattr(browser_login, "_firefox", firefox)
    monkeypatch.setattr(browser_login, "_sleep", lambda seconds: None)
    monkeypatch.setattr(shutil, "rmtree", rmtree)
    try:
        assert browser_login.log_in("Firefox", "firefox") == LOGIN
        assert profiles[0].exists() is (holds is None)
        assert (str(profiles[0]) in caplog.text) is (holds is None)
    finally:
        real(profiles[0], ignore_errors=True)


# ------------------------------------------------------------------- Safari

@pytest.fixture
def safari(tmp_path):
    contents = tmp_path / "Safari.app" / "Contents"
    contents.mkdir(parents=True)
    contents.joinpath("Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": "26.6.2"}))
    return str(tmp_path / "Safari.app")


@pytest.mark.parametrize(
    "code,cookies,problem",
    [(0, COOKIES, None), (0, {"sess": "visitor"}, "before you were logged in"), (1, {}, "couldn't show")],
)
def test_the_login_from_the_safari_window(monkeypatch, kept, safari, code, cookies, problem):
    def window(args, **options):
        assert args[-4:] == ["https://onlyfans.com/", "bcTokenSha", "26.6.2", "OnlyFans"]
        assert options["input"] == browser_login.safari_window.SCRIPT.replace("PAGE_SCRIPTS", browser_login.SCRIPTS)
        found = json.dumps({"cookies": cookies, "token": TOKEN, "agent": AGENT, "scripts": SIGNER})
        return SimpleNamespace(returncode=code, stdout="" if code else found, stderr="execution error")

    monkeypatch.setattr(browser_login, "_run", window)
    if problem:
        with pytest.raises(browser_login.LoginError, match=problem):
            browser_login.log_in("Safari", safari)
    else:
        assert browser_login.log_in("Safari", safari) == LOGIN
    assert named(kept) == ([] if problem else [SIGNER])


@pytest.mark.slow
@pytest.mark.skipif(sys.platform != "darwin", reason="opens a real window, on a Mac")
@pytest.mark.parametrize("close", ["win.performClose(null)", "app.terminate(null)"])
def test_the_real_safari_window(monkeypatch, close):
    """A made-up site: a click, a key and Enter log in, on a page it opens in a new window."""

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            page = b"""<form action="/feed" target="_blank">
                <input name="typed" style="position: fixed; inset: 0; width: 100%; height: 100%"></form>"""
            if self.path == "/feed?typed=x":
                for name, value in COOKIES.items():
                    self.send_header("Set-Cookie", f"{name}={value.replace(' ', '_')}; HttpOnly; Path=/")
                page = f"<h1>made-up feed</h1><script>localStorage.setItem('bcTokenSha', '{TOKEN}')</script>".encode()
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *args):
            pass

    script = browser_login.safari_window.SCRIPT
    start, look = "  app.run;\n", "if (open) return look();"
    assert script.count(start) == script.count(look) == 1
    # what a person does, one step a second, and then it closes by itself
    person = """
  const at = $.NSMakePoint(500, 400), now = () => $.NSProcessInfo.processInfo.systemUptime;
  const click = (type) => app.postEventAtStart($.NSEvent.mouseEventWithTypeLocationModifierFlagsTimestampWindowNumberContextEventNumberClickCountPressure(
    type, at, 0, now(), win.windowNumber, null, 0, 1, 1), false);
  const press = (text, code) => { for (const type of [$.NSEventTypeKeyDown, $.NSEventTypeKeyUp])
    app.postEventAtStart($.NSEvent.keyEventWithTypeLocationModifierFlagsTimestampWindowNumberContextCharactersCharactersIgnoringModifiersIsARepeatKeyCode(
      type, at, 0, now(), win.windowNumber, null, $(text), $(text), false, code), false); };
  const steps = {
    3: () => { click($.NSEventTypeLeftMouseDown); click($.NSEventTypeLeftMouseUp); },
    4: () => press("x", 7),
    5: () => press("\\r", 36),
    8: () => CLOSE,
  };
  let seconds = 0;
""".replace("CLOSE", close)
    script = script.replace(start, person + start)
    script = script.replace(look, "if (open) { (steps[++seconds] || (() => {}))(); return look(); }")
    monkeypatch.setattr(browser_login.safari_window, "SCRIPT", script)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        monkeypatch.setattr(browser_login, "ONLYFANS", browser_login.dataclasses.replace(browser_login.ONLYFANS, url=f"http://127.0.0.1:{server.server_port}/"))
        try:
            login = browser_login.log_in("Safari", browser_login.SAFARI)
        finally:
            server.shutdown()
    agent = login.pop("user_agent")
    assert login == {key: value for key, value in LOGIN.items() if key != "user_agent"}
    assert "Version/" in agent and agent.endswith(" Safari/605.1.15")


def test_safari_is_offered_on_a_mac(monkeypatch, safari):
    monkeypatch.setattr(browser_login, "SAFARI", safari)
    monkeypatch.setattr(browser_login, "_find", lambda *where: None)
    monkeypatch.setattr(browser_login.sys, "platform", "win32")
    assert browser_login.installed() == {}
    monkeypatch.setattr(browser_login.sys, "platform", "darwin")
    assert browser_login.installed() == {"Safari": safari}


def test_safari_window_script_hardening():
    script = browser_login.safari_window.SCRIPT
    # test_the_real_safari_window hooks into these exact markers
    assert script.count("  app.run;\n") == 1
    assert script.count("if (open) return look();") == 1
    # expired-cookie filtering, case-insensitive host match, popup lifecycle,
    # final cookie flush on close, and 64-bit NSApplicationTerminateReply type
    assert "cookie.expiresDate" in script
    assert ".toLowerCase()" in script
    assert '"webViewDidClose:"' in script
    assert 'types: ["unsigned long", ["id"]]' in script
    assert "readCookies(finish)" in script


def test_safari_prompt_notes_and_full_disk_access_hint(monkeypatch):
    said = []
    monkeypatch.setattr(
        prompt.console,
        "get_other_console",
        lambda: SimpleNamespace(print=lambda text, **k: said.append(text)),
    )
    monkeypatch.setattr(browser_login, "installed", lambda: {"Safari": "/Applications/Safari.app", "Chrome": "chrome"})
    monkeypatch.setattr(prompt.browser_login, "log_in", lambda name, path, site=None: dict(LOGIN))

    assert prompt.browser_window_login("Safari") == LOGIN
    assert "upload a file or use your camera" in said[-1]

    said.clear()
    assert prompt.browser_window_login("Chrome") == LOGIN
    assert "upload a file or use your camera" not in said[-1]

    said.clear()
    monkeypatch.setattr(
        prompt.browser_cookie3,
        "safari",
        lambda **kw: (_ for _ in ()).throw(PermissionError("Operation not permitted")),
    )
    assert prompt.browser_cookie_helper({}, "Safari") is None
    assert "Full Disk Access" in said[-1]
    assert "Log In With Safari" in said[-1]


# ------------------------------------------------------------------ the menu

def test_the_menu_offers_only_the_browsers_that_are_installed(monkeypatch):
    shown = {}
    monkeypatch.setattr(browser_login, "installed", lambda: {"Firefox": "firefox"})
    monkeypatch.setattr(
        auth_prompts.promptClasses, "batchConverter", lambda q: shown.update(q) or {"browser": "quit"}
    )
    auth_prompts.prompt_for_browser_auth()
    offered = [c for c in shown["choices"] if isinstance(c, str) and c.startswith(browser_login.CHOICE)]
    assert offered == ["Log In With Firefox"]


def test_a_login_is_saved_and_a_failed_one_goes_back_to_the_menu(monkeypatch, tmp_path):
    file = tmp_path / "auth.json"
    monkeypatch.setattr(make.common_paths, "get_auth_file", lambda: file)
    monkeypatch.setattr(make, "check_auth_warning", lambda auth: True)
    monkeypatch.setattr(make.console_, "get_other_console", lambda: SimpleNamespace(print=lambda *a, **k: None))
    monkeypatch.setattr(browser_login, "installed", lambda: {"Edge": "edge"})

    def failed(name, path, site=None):
        raise browser_login.LoginError("closed")

    monkeypatch.setattr(prompt.browser_login, "log_in", failed)
    assert make._make_auth_attempt(None, "Log In With Edge") is None
    assert not file.exists()
    monkeypatch.setattr(prompt.browser_login, "log_in", lambda name, path, site=None: dict(LOGIN))
    make._make_auth_attempt(None, "Log In With Edge")
    assert json.loads(file.read_text(encoding="utf-8")) == LOGIN


def test_a_profile_left_by_a_login_that_was_cut_off_is_deleted(monkeypatch, tmp_path):
    """Closing the terminal ends the app before it can delete the profile, which holds the login."""
    monkeypatch.setattr(browser_login.tempfile, "tempdir", str(tmp_path))
    old = time.time() - 3600
    for name in ("ofscraper-login-left", "ofscraper-login-open", "ofscraper-login-new", "other"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "cookies.sqlite").touch()
        if not name.endswith("new"):
            os.utime(tmp_path / name, (old, old))
    monkeypatch.setattr(browser_login, "_using", lambda p: ["it"] if str(p).endswith("open") else [])
    monkeypatch.setattr(browser_login, "_chromium", lambda path, profile, page, site: dict(LOGIN))
    assert browser_login.log_in("Edge", "edge") == LOGIN
    assert {p.name for p in tmp_path.iterdir()} == {"ofscraper-login-open", "ofscraper-login-new", "other"}


def test_no_browser_is_offered_without_a_screen(monkeypatch):
    monkeypatch.setattr(browser_login.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(browser_login.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert browser_login.installed() == {}
    monkeypatch.setenv("DISPLAY", ":0")
    assert browser_login.installed()["Firefox"] == "/usr/bin/firefox"


def test_a_late_answer_isnt_taken_for_the_next_one():
    """A call that took too long is answered while the next one waits."""
    class Slow:
        def __init__(self):
            self.answers = asyncio.Queue()
            self.calls = []

        async def send_json(self, call):
            self.calls.append(call)
            if len(self.calls) == 2:
                for asked in self.calls:
                    self.answers.put_nowait({"id": asked["id"], "result": {"to": asked["method"]}})

        async def receive_json(self):
            return await self.answers.get()

    async def go():
        ws = Slow()
        with pytest.raises(TimeoutError):
            await browser_login._call(ws, "First")
        return await browser_login._call(ws, "Second")

    was, browser_login.CLOSE_TIMEOUT = browser_login.CLOSE_TIMEOUT, 0.05
    try:
        assert asyncio.run(go()) == {"to": "Second"}
    finally:
        browser_login.CLOSE_TIMEOUT = was


@pytest.mark.slow
@pytest.mark.skipif(sys.platform == "win32", reason="Windows ends a program at once")
def test_a_browser_that_ignores_being_ended_is_killed(monkeypatch, tmp_path):
    monkeypatch.setattr(browser_login, "CLOSE_TIMEOUT", 1)
    code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('up', flush=True); time.sleep(60)"
    program = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stdout=subprocess.PIPE)
    try:
        program.stdout.readline()
        browser_login._end(tmp_path)
        assert program.wait(5)
    finally:
        program.kill()
        program.wait()
        program.stdout.close()


@pytest.mark.parametrize("error", [
    sqlite3.DatabaseError("file is not a database"),
    browser_login.browser_cookie3.BrowserCookieError("Unable to read database file"),
    plistlib.InvalidFileException(),
    json.JSONDecodeError("Expecting value", "", 0),
    KeyError("CFBundleShortVersionString"),
])
def test_a_browser_that_cant_be_read_goes_back_to_the_menu(monkeypatch, error):
    def fails(name, path, site=None):
        raise error

    said = []
    monkeypatch.setattr(browser_login, "installed", lambda: {"Edge": "edge"})
    monkeypatch.setattr(prompt.browser_login, "log_in", fails)
    monkeypatch.setattr(prompt.console, "get_other_console",
                        lambda: SimpleNamespace(print=lambda text, **k: said.append(text)))
    assert prompt.browser_window_login("Edge") is None
    assert "couldn't be read" in said[-1]


# ------------------------------------------------------------------- Fansly

FANSLY_TOKEN = "fT0k3n" * 12
FANSLY_SESSION = json.dumps({"id": "1", "accountId": "2", "token": FANSLY_TOKEN})
FANSLY_LOGIN = {"authorization_token": FANSLY_TOKEN, "user_agent": AGENT}


def snappy_literal(data: bytes) -> bytes:
    """Raw Snappy data that holds ``data`` as one literal, as Firefox could write it."""
    assert 60 < len(data) <= 256
    return bytes([len(data), 60 << 2, len(data) - 1]) + data if len(data) < 128 else (
        bytes([len(data) & 0x7F | 0x80, len(data) >> 7, 60 << 2, len(data) - 1]) + data
    )


@pytest.mark.parametrize(
    "packed,unpacked",
    [
        (b"\x0b\x08abc\x11\x03", b"abcabcabcab"),  # a copy at a 1-byte offset, overlapping itself
        (b"\x08\x08abc\x12\x03\x00", b"abcabcab"),  # at a 2-byte offset
        (snappy_literal(FANSLY_SESSION.encode()), FANSLY_SESSION.encode()),
    ],
)
def test_snappy_is_unpacked(packed, unpacked):
    assert browser_login._unsnappy(packed) == unpacked


@pytest.mark.parametrize(
    "packed",
    [
        b"",
        b"\x05\x08abc",
        b"\x04\x08abc\x11\x09",
        b"\x03\x08ab",
        b"\x02\x08ab",
        b"\x00\xf0",
        b"\x04\x08abc\x02\x01",
        b"\x04\x08abc\x03\x01\x00",
    ],
)
def test_broken_snappy_is_a_value_error(packed):
    with pytest.raises(ValueError):
        browser_login._unsnappy(packed)


@pytest.mark.parametrize(
    "session",
    [None, "not json", json.dumps({"token": "short"}), json.dumps(["x"]), json.dumps({"id": "1"})],
)
def test_a_fansly_page_without_a_session_isnt_a_login(session):
    assert browser_login._fansly_auth({}, FANSLY_SESSION, AGENT) == FANSLY_LOGIN
    assert browser_login._fansly_auth({}, session, AGENT) is None
    assert browser_login._fansly_auth({}, FANSLY_SESSION, None) is None


class FanslyChromium(Chromium):
    """Fansly keeps its login in localStorage only: a session from the third look on."""

    page_url = "https://fansly.com/home"

    def answer(self, path, method):
        if method == "Runtime.evaluate":
            assert path == "/page"
            session = FANSLY_SESSION if self.logs_in and self.looks > 2 else None
            return {"result": {"value": json.dumps([session, AGENT, ""])}}
        return super().answer(path, method)


@pytest.mark.parametrize("logs_in", [True, False])
def test_fansly_in_a_chromium_window(monkeypatch, chromium, kept, logs_in):
    monkeypatch.setattr(sys.modules[__name__], "Chromium", FanslyChromium)
    started = chromium(logs_in=logs_in)
    if logs_in:
        assert browser_login.log_in("Chrome", "chrome", browser_login.FANSLY) == FANSLY_LOGIN
    else:
        with pytest.raises(browser_login.LoginError, match="before you were logged in"):
            browser_login.log_in("Chrome", "chrome", browser_login.FANSLY)
    assert started[0].args[-1] == "https://fansly.com/"
    assert kept == []  # OnlyFans' signing rule isn't read from Fansly


@pytest.mark.parametrize("conversion", [0, 1], ids=["utf-16", "utf-8"])
@pytest.mark.parametrize("compression", [0, 1], ids=["as is", "snappy"])
def test_fansly_in_a_firefox_window(monkeypatch, kept, conversion, compression):
    monkeypatch.setattr(browser_login, "_sleep", lambda seconds: time.sleep(min(seconds, 0.05)))
    sent_to = []

    def browser(args, **_):
        profile = browser_login.pathlib.Path(args[args.index("-profile") + 1])
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
        try:
            opener.open(urllib.request.Request(args[-1], headers={"User-Agent": AGENT}), timeout=10)
        except urllib.error.HTTPError as e:
            sent_to.append(e.headers["Location"])
            e.close()
        storage = profile / "storage" / "default" / "https+++fansly.com" / "ls"
        storage.mkdir(parents=True)
        encoding = "utf-8" if conversion else ("utf-16-le" if sys.byteorder == "little" else "utf-16-be")
        value = FANSLY_SESSION.encode(encoding)
        with contextlib.closing(sqlite3.connect(storage / "data.sqlite")) as db:
            db.execute("CREATE TABLE data (key, conversion_type, compression_type, value)")
            db.execute(
                "INSERT INTO data VALUES ('session_active_session', ?, ?, ?)",
                (conversion, compression, snappy_literal(value) if compression else value),
            )
            db.commit()

    monkeypatch.setattr(browser_login, "_run", browser)
    assert browser_login.log_in("Firefox", "firefox", browser_login.FANSLY) == FANSLY_LOGIN
    assert sent_to == ["https://fansly.com/"]
    assert kept == []


def test_fansly_in_the_safari_window(monkeypatch, kept, safari):
    def window(args, **options):
        assert args[-4:] == ["https://fansly.com/", "session_active_session", "26.6.2", "Fansly"]
        found = json.dumps({"cookies": {}, "token": FANSLY_SESSION, "agent": AGENT, "scripts": ""})
        return SimpleNamespace(returncode=0, stdout=found, stderr="")

    monkeypatch.setattr(browser_login, "_run", window)
    assert browser_login.log_in("Safari", safari, browser_login.FANSLY) == FANSLY_LOGIN
    assert kept == []


def test_the_fansly_login_offers_a_browser_and_saves_its_login(monkeypatch, tmp_path):
    import ofscraper.sites.fansly.auth as fansly_auth

    file = tmp_path / "fansly_auth.json"
    monkeypatch.setattr(fansly_auth, "auth_path", lambda: file)
    monkeypatch.setattr(fansly_auth, "hide_token", lambda token: None)
    monkeypatch.setattr(browser_login, "installed", lambda: {"Edge": "edge"})
    monkeypatch.setattr(prompt.console, "get_other_console", lambda: SimpleNamespace(print=lambda *a, **k: None))
    asked, opened = [], []
    answers = iter(["Log In With Edge", "Log In With Edge"])

    def choose(question):
        asked.append(question["choices"])
        return {"login": next(answers)}

    def log_in(name, path, site=None):
        opened.append((name, path, site))
        if len(opened) == 1:
            raise browser_login.LoginError(browser_login.CLOSED)
        return dict(FANSLY_LOGIN)

    import ofscraper.prompts.promptConvert as promptClasses

    monkeypatch.setattr(promptClasses, "batchConverter", choose)
    monkeypatch.setattr(browser_login, "log_in", log_in)
    monkeypatch.setattr(fansly_auth, "token_prompt", lambda current: pytest.fail("asked for the token"))
    saved = fansly_auth.make_auth(fansly_auth.empty(), browser=True)
    # the first window was closed early: back to the choice, then saved
    assert asked == [["Log In With Edge", fansly_auth.BY_HAND]] * 2
    assert opened == [("Edge", "edge", browser_login.FANSLY)] * 2
    assert saved["authorization_token"] == FANSLY_TOKEN
    on_disk = json.loads(file.read_text(encoding="utf-8"))
    assert (on_disk["authorization_token"], on_disk["user_agent"]) == (FANSLY_TOKEN, AGENT)


def test_fansly_browser_login_can_be_cancelled_with_escape(monkeypatch, tmp_path):
    import ofscraper.prompts.promptConvert as promptClasses
    import ofscraper.sites as sites
    import ofscraper.sites.fansly.auth as fansly_auth
    from ofscraper.prompts.cancel import PromptCancelled, _can_cancel
    from ofscraper.tui.settings_editor import _default_browser_login

    file = tmp_path / "fansly_auth.json"
    monkeypatch.setattr(sites, "is_fansly", lambda: True)
    monkeypatch.setattr(fansly_auth, "auth_path", lambda: file)
    monkeypatch.setattr(browser_login, "installed", lambda: {"Edge": "edge"})
    monkeypatch.setattr(prompt.console, "get_other_console", lambda: SimpleNamespace(print=lambda *a, **k: None))
    seen_cancel = []
    answers = iter([fansly_auth.BY_HAND])

    def choose(question):
        seen_cancel.append(_can_cancel.get())
        try:
            return {"login": next(answers)}
        except StopIteration:
            raise PromptCancelled()

    def cancel_token(current):
        assert _can_cancel.get() is True
        raise PromptCancelled()

    monkeypatch.setattr(promptClasses, "batchConverter", choose)
    monkeypatch.setattr(fansly_auth, "token_prompt", cancel_token)
    _default_browser_login()
    # Esc in manual entry returned to the browser choice; Esc there left without saving
    assert seen_cancel == [True, True]
    assert not file.exists()
