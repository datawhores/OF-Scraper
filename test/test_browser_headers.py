"""Which headers go to OnlyFans' API and to its file hosts (#945).

The expected browser values are from captures of Edge 156 to 159, and from
Edge 159 and Firefox 162 opening a page on a local HTTP/1.1 server."""

import asyncio
import logging
import socket
from datetime import date
from types import SimpleNamespace

import pytest
from aiohttp import web

import ofscraper.commands.scraper.actions.utils.globals as common_globals
import ofscraper.managers.sessionmanager.browser as browser
import ofscraper.managers.sessionmanager.sessionmanager as sm
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings
from ofscraper.managers.sessionmanager.ofsession import OFSessionManager, download_session

EDGE = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{0}.0.0.0 Safari/537.36 Edg/{0}.0.0.0"
CHROME = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
FIREFOX = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"
SAFARI = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15"
FIREFOX_PHONE = "Mozilla/5.0 (Android 16; Mobile; rv:162.0) Gecko/162.0 Firefox/162.0"
API = "https://onlyfans.com/api2/v2/users/me"
PHOTO = "https://cdn2.onlyfans.com/files/a/b/photo.jpg?Policy=x"
VIDEO = "https://cdn2.onlyfans.com/files/a/b/video.mp4"
DASH = "https://cdn2.onlyfans.com/dash/files/a/b/video.mp4"
OWN = {"app-token", "user-id", "x-bc", "sign", "time"}
AUTH = {"sess": "made-up", "auth_id": "1", "auth_uid": "", "user_agent": EDGE.format(157), "x-bc": "made-up"}


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    values = {"BROWSER_HEADERS": False}
    real = of_env.getattr
    monkeypatch.setattr(of_env, "getattr", lambda key, default=None: values.get(key, real(key, default)))
    monkeypatch.setattr(settings, "get_settings", lambda *a, **k: SimpleNamespace(
        download_limit=0, ssl_verify="false", cached_disabled=True, anon=False, site="onlyfans"))
    monkeypatch.setattr(common_globals, "log", logging.getLogger("test"), raising=False)
    monkeypatch.setattr(sm.auth_requests.auth_file, "read_auth", lambda *a, **k: AUTH)
    monkeypatch.setattr(sm.auth_requests, "create_sign", lambda url, headers: headers.update(sign="s", time="1"))
    monkeypatch.setattr(browser, "_revision", None)
    monkeypatch.setattr(browser, "_warned", set())
    return values


def _headers(url, headers=None, method="get"):
    return sm.sessionManager.__new__(sm.sessionManager)._create_headers(headers, url, True, False, method)


@pytest.mark.parametrize("url", [PHOTO, VIDEO, DASH, "https://CDN3.OnlyFans.com./x.jpg"])
def test_a_file_is_asked_for_without_the_api_headers(url):
    assert _headers(url, {"Range": "bytes=5-"}) == {
        "Range": "bytes=5-", "accept": "application/json, text/plain, */*",
        "referer": "https://onlyfans.com", "user-agent": AUTH["user_agent"]}


@pytest.mark.parametrize("url", [API, "https://onlyfans.com/api2/v2/users/media/1/drm/post/2?type=widevine"])
def test_the_api_gets_what_it_got_before(url):
    assert set(_headers(url)) == OWN | {"accept", "referer", "user-agent"}


def _wire(session_cls, urls, monkeypatch, reply_headers=None):
    """The headers a local server gets, standing in for OnlyFans' hosts."""
    seen = []

    class Local:
        def __init__(self, *a):
            pass

        async def resolve(self, host, port=0, family=socket.AF_INET):
            return [{"hostname": host, "host": "127.0.0.1", "port": port, "family": socket.AF_INET, "proto": 0, "flags": 0}]

        async def close(self):
            pass

        def clear(self):
            pass

    monkeypatch.setattr(sm.addresses, "Resolver", Local)

    async def handle(request):
        seen.append({k.lower(): v for k, v in request.headers.items()})
        return web.Response(text="{}", headers=reply_headers)

    async def go():
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handle)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            async with session_cls(retries=1, wait_min=0, wait_max=0) as c:
                for host, path in urls:
                    async with c.requests_async(url=f"http://{host}:{port}{path}") as r:
                        assert r.status == 200
        finally:
            await runner.cleanup()

    asyncio.run(go())
    return seen


def test_on_the_wire_a_download_keeps_the_cookies_only(monkeypatch):
    (sent,) = _wire(download_session, [("cdn2.onlyfans.com", "/a.jpg")], monkeypatch)
    assert not OWN & set(sent)
    assert "sess=made-up" in sent["cookie"]


def test_on_the_wire_the_api_version_is_sent_back(monkeypatch, setup):
    setup["BROWSER_HEADERS"] = True
    paths = [("onlyfans.com", "/api2/v2/init"), ("onlyfans.com", "/api2/v2/users/me"), ("cdn2.onlyfans.com", "/a.jpg")]
    first, second, photo = _wire(OFSessionManager, paths, monkeypatch, {"x-of-rev": "202612151212-aaaaaaaaaa"})
    assert OWN <= set(first) and "x-of-rev" not in first
    assert second["x-of-rev"] == "202612151212-aaaaaaaaaa"
    assert "x-of-rev" not in photo


@pytest.mark.parametrize("bad_rev", [
    "",
    "   ",
    "not-a-revision",
    "202612151212-aaaaaaaaaa\r\nX-Injected: 1",
    "202612151212-aaaaaaaaaa\n",
    "202612151212-zzzzzzzzzz",
    "202612151212-" + "a" * 41,
    "202612151212-abc",
    "٢٠٢٦١٢١٥١٢١٢-aaaaaaaaaa",
    12345,
    None,
])
def test_malformed_revision_header_is_ignored(setup, bad_rev):
    setup["BROWSER_HEADERS"] = True
    browser.remember_revision(API, {"x-of-rev": bad_rev})
    assert "x-of-rev" not in browser.headers_for(API, CHROME)

    # A valid revision is kept and not overwritten by a subsequent bad value
    browser.remember_revision(API, {"x-of-rev": "202612151212-a1b2c3d4e5"})
    browser.remember_revision(API, {"x-of-rev": bad_rev})
    assert browser.headers_for(API, CHROME)["x-of-rev"] == "202612151212-a1b2c3d4e5"


def test_revision_header_from_non_api_host_is_ignored(setup):
    setup["BROWSER_HEADERS"] = True
    browser.remember_revision(PHOTO, {"x-of-rev": "202612151212-a1b2c3d4e5"})
    assert "x-of-rev" not in browser.headers_for(API, CHROME)


@pytest.mark.parametrize("version, brands", [
    (156, '"Not:A-Brand";v="8", "Chromium";v="156", "Microsoft Edge";v="156"'),
    (157, '"Not-A.Brand";v="99", "Microsoft Edge";v="157", "Chromium";v="157"'),
    (158, '"Chromium";v="158", "Not.A/Brand";v="24", "Microsoft Edge";v="158"'),
    (159, '"Microsoft Edge";v="159", "Not/A)Brand";v="8", "Chromium";v="159"'),
])
def test_the_browser_name_header_matches_real_ones(version, brands):
    assert browser._brands(EDGE.format(version)) == brands


def test_browser_headers_by_kind(setup):
    setup["BROWSER_HEADERS"] = True
    same = {
        "accept-language": "en-US,en;q=0.9", "referer": "https://onlyfans.com/", "user-agent": AUTH["user_agent"],
        "sec-ch-ua": '"Not-A.Brand";v="99", "Microsoft Edge";v="157", "Chromium";v="157"',
        "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"Windows"'}

    def fetch(site, mode, dest):
        return {"sec-fetch-site": site, "sec-fetch-mode": mode, "sec-fetch-dest": dest}

    assert _headers(PHOTO) == {**same, **fetch("same-site", "no-cors", "image"), "accept": browser._PHOTO}
    assert _headers(VIDEO) == {**same, **fetch("same-site", "no-cors", "video"), "accept": "*/*"}
    assert _headers(DASH) == {**same, **fetch("same-site", "cors", "empty"), "accept": "*/*", "origin": "https://onlyfans.com"}
    api = _headers(API)
    assert {k: v for k, v in api.items() if k not in OWN} == {
        **same, **fetch("same-origin", "cors", "empty"), "accept": "application/json, text/plain, */*"}
    assert OWN <= set(api)
    assert set(_headers(API, method="post")) - set(api) == {"origin"}


def test_chrome_on_a_mac(setup):
    setup["BROWSER_HEADERS"] = True
    headers = browser.headers_for(API, CHROME)
    assert headers["sec-ch-ua"] == '"Not-A.Brand";v="99", "Google Chrome";v="157", "Chromium";v="157"'
    assert headers["sec-ch-ua-platform"] == '"macOS"'


def test_firefox(setup):
    setup["BROWSER_HEADERS"] = True
    same = {"accept-language": "en-US,en;q=0.9", "referer": "https://onlyfans.com/"}

    def fetch(site, mode, dest):
        return {"sec-fetch-site": site, "sec-fetch-mode": mode, "sec-fetch-dest": dest}

    assert browser.headers_for(API, FIREFOX) == {**same, **fetch("same-origin", "cors", "empty")}
    assert browser.headers_for(API, FIREFOX, "POST")["origin"] == "https://onlyfans.com"
    assert browser.headers_for(PHOTO, FIREFOX) == {
        **same, **fetch("same-site", "no-cors", "image"), "priority": "u=4, i",
        "accept": "image/avif,image/jxl,image/webp,image/png,image/svg+xml,image/*;q=0.8,*/*;q=0.5"}
    assert browser.headers_for(VIDEO, FIREFOX) == {
        **same, **fetch("same-site", "no-cors", "video"), "priority": "u=4",
        "accept": "video/webm,video/ogg,video/*;q=0.9,application/ogg;q=0.7,audio/*;q=0.6,*/*;q=0.5"}
    assert browser.headers_for(DASH, FIREFOX) == {
        **same, **fetch("same-site", "cors", "empty"), "accept": "*/*", "origin": "https://onlyfans.com"}


@pytest.mark.parametrize("agent", [SAFARI, FIREFOX_PHONE, CHROME + " OPR/120.0.0.0", "", None])
def test_another_browser_gets_nothing_extra_and_one_warning(setup, caplog, agent):
    setup["BROWSER_HEADERS"] = True
    with caplog.at_level(logging.WARNING, logger="shared"):
        assert browser.headers_for(API, agent) == browser.headers_for(PHOTO, agent) == {}
    assert len(caplog.records) == 1


def test_off_or_another_host_adds_nothing(setup):
    assert browser.headers_for(API, CHROME) == {}
    setup["BROWSER_HEADERS"] = True
    for url in ("https://example.invalid/a.jpg", "https://evil-onlyfans.com/api2/v2/x", "https://onlyfans.com.evil.invalid/"):
        assert browser.headers_for(url, CHROME) == {}


@pytest.mark.parametrize("agent, today, found", [
    (EDGE.format(159), date(2026, 12, 22), None),
    (EDGE.format(146), date(2026, 12, 22), None),
    (EDGE.format(120), date(2026, 12, 22), "Chrome 120"),
    # Firefox 140 ESR is still supported through Sep 2026 (~15 months), then flagged after EOL
    (FIREFOX, date(2026, 9, 15), None),
    (FIREFOX, date(2026, 12, 22), "Firefox 140"),
    # Firefox 128 ESR is still supported through Sep 2025, then flagged after EOL
    (FIREFOX.replace("140", "128"), date(2025, 9, 15), None),
    (FIREFOX.replace("140", "128"), date(2025, 12, 22), "Firefox 128"),
    (FIREFOX.replace("140", "150"), date(2026, 12, 22), None),
    ("made up", date(2026, 12, 22), None),
    (None, date(2026, 12, 22), None),
])
def test_an_old_user_agent(agent, today, found):
    assert browser.outdated(agent, today) == found


def test_doctor_warns_when_user_agent_is_outdated(tmp_path):
    import json

    import ofscraper.commands.doctor as doctor

    (tmp_path / "auth.json").write_text(
        json.dumps({"sess": "s", "auth_id": "1", "x-bc": "x", "user_agent": EDGE.format(120)}),
        encoding="utf-8",
    )
    report = doctor.Report()
    doctor.check_onlyfans_auth(tmp_path, report)
    ua_checks = [entry for entry in report.results if entry["check"] == "OnlyFans user agent"]
    assert len(ua_checks) == 1
    assert ua_checks[0]["status"] == doctor.WARN
    assert "Chrome 120" in ua_checks[0]["detail"]
