"""curl_cffi browser TLS + HTTP/2 transport tests (#945)."""

import asyncio
import http.server
import json
import logging
import socket
import threading
import time
from types import SimpleNamespace

import pytest
from aiohttp import web

import ofscraper.commands.scraper.actions.utils.globals as common_globals
import ofscraper.data.api.init as init
import ofscraper.main.close.exit_status as exit_status
import ofscraper.managers.sessionmanager.curl_transport as curl_transport
import ofscraper.managers.sessionmanager.refusing as refusing
import ofscraper.managers.sessionmanager.sessionmanager as sm
import ofscraper.utils.auth.request as auth_requests
import ofscraper.utils.host_allowlist as host_allowlist
import ofscraper.utils.of_env.of_env as of_env
from ofscraper.managers.sessionmanager.ofsession import (
    OFSessionManager,
    download_session,
    metadata_session,
)


@pytest.mark.parametrize(
    "ua, expected",
    [
        (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36",
            "chrome154",
        ),
        (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36 Edg/157.0.0.0",
            "chrome154",
        ),
        (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/101.0.0.0 Safari/537.36 Edg/101.0.0.0",
            "edge101",
        ),
        (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36",
            "chrome152_macos",
        ),
        (
            "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Mobile Safari/537.36",
            "chrome131_android",
        ),
        (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:162.0) Gecko/20100101 Firefox/162.0",
            "firefox160",
        ),
        (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0",
            "firefox135",
        ),
        (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15",
            "safari260",
        ),
        (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.4 Mobile/15E148 Safari/604.1",
            "safari184_ios",
        ),
        ("", curl_transport.DEFAULT_IMPERSONATE),
        (None, curl_transport.DEFAULT_IMPERSONATE),
    ],
)
def test_impersonate_target_matches_user_agent(ua, expected):
    assert curl_transport.impersonate_target(ua) == expected


def test_resolve_overrides_filters_refused_addresses(monkeypatch):
    refusing.reset()
    try:
        monkeypatch.setattr(
            curl_transport,
            "_getaddrinfo",
            lambda host, port, type=0: [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.51.100.1", port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.51.100.2", port)),
            ],
        )
        assert curl_transport.resolve_overrides("https://cdn2.onlyfans.com/a.jpg") == []
        refusing._refusing["cdn2.onlyfans.com"] = {"198.51.100.1"}
        assert curl_transport.resolve_overrides("https://cdn2.onlyfans.com/a.jpg") == [
            "cdn2.onlyfans.com:443:198.51.100.2"
        ]
        # When every address refused, refusing.without resets and returns all
        refusing._refusing["cdn2.onlyfans.com"] = {"198.51.100.1", "198.51.100.2"}
        assert curl_transport.resolve_overrides("https://cdn2.onlyfans.com/a.jpg") == []
    finally:
        refusing.reset()


@pytest.fixture
def curl_env(monkeypatch, patch_settings):
    patch_settings(download_limit=0, ssl_verify="false", cached_disabled=True, anon=False, site="onlyfans")
    real = of_env.getattr
    monkeypatch.setattr(
        of_env,
        "getattr",
        lambda key, default=None: True if key == "BROWSER_TRANSPORT" else real(key, default),
    )
    monkeypatch.setattr(common_globals, "log", logging.getLogger("test"), raising=False)
    monkeypatch.setattr(
        sm.auth_requests.auth_file,
        "read_auth",
        lambda *a, **k: {
            "sess": "made-up-sess",
            "auth_id": "1",
            "auth_uid": "",
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36",
            "x-bc": "made-up-xbc",
        },
    )
    monkeypatch.setattr(
        sm.auth_requests,
        "create_sign",
        lambda url, headers: headers.update(sign="sig", time="12345"),
    )


def test_session_manager_async_and_sync_over_curl_transport(curl_env):
    seen = []
    evil_port = [0]

    async def handle_json(request):
        seen.append(("json", dict(request.headers)))
        return web.Response(text=json.dumps({"hello": "curl"}), content_type="application/json")

    async def handle_stream(request):
        seen.append(("stream", dict(request.headers)))
        return web.Response(body=b"0123456789abcdef" * 4)

    async def handle_redirect(request):
        raise web.HTTPFound(location=f"http://127.0.0.1:{evil_port[0]}/landed")

    async def handle_landed(request):
        seen.append(("landed", {k.lower(): v for k, v in request.headers.items()}))
        return web.Response(text="ok")

    async def run_all():
        app1 = web.Application()
        app1.router.add_get("/json", handle_json)
        app1.router.add_get("/stream", handle_stream)
        app1.router.add_get("/redir", handle_redirect)
        runner1 = web.AppRunner(app1)
        await runner1.setup()
        site1 = web.TCPSite(runner1, "localhost", 0)
        await site1.start()
        p1 = site1._server.sockets[0].getsockname()[1]

        app2 = web.Application()
        app2.router.add_get("/landed", handle_landed)
        runner2 = web.AppRunner(app2)
        await runner2.setup()
        site2 = web.TCPSite(runner2, "127.0.0.1", 0)
        await site2.start()
        evil_port[0] = site2._server.sockets[0].getsockname()[1]

        try:
            async with sm.sessionManager(retries=1, wait_min=0, wait_max=0) as c:
                assert c._is_curl is True
                async with c.requests_async(url=f"http://localhost:{p1}/json") as r:
                    assert r.status == 200 and r.ok
                    assert r.came_from in ("127.0.0.1", "::1")
                    assert await r.json_() == {"hello": "curl"}

                async with c.requests_async(url=f"http://localhost:{p1}/stream") as r:
                    chunks = [chunk async for chunk in r.iter_chunked(16)]
                    assert b"".join(chunks) == b"0123456789abcdef" * 4
                    assert r.eof() is True

                # Redirect from localhost -> 127.0.0.1 (different host, outside allowlist)
                # must drop login headers (sign, x-bc, app-token) and Cookie!
                async with c.requests_async(
                    url=f"http://localhost:{p1}/redir",
                    actions=[sm.SIGN, sm.COOKIES, sm.HEADERS],
                ) as r:
                    assert r.status == 200
                    assert await r.text_() == "ok"

            # Sync path too (run in thread so the event loop stays free to serve)
            def sync_fetch():
                with sm.sessionManager(retries=1, wait_min=0, wait_max=0) as c:
                    assert c._is_curl is True
                    with c.requests(url=f"http://localhost:{p1}/json") as r:
                        assert r.status == 200 and r.ok
                        return r.json_()

            assert await asyncio.to_thread(sync_fetch) == {"hello": "curl"}
        finally:
            await runner1.cleanup()
            await runner2.cleanup()

    asyncio.run(run_all())
    landed = [hdrs for kind, hdrs in seen if kind == "landed"][0]
    assert "sign" not in landed
    assert "x-bc" not in landed
    assert "cookie" not in landed


def test_signed_cdn_403_not_retried_under_curl_transport():
    resp = SimpleNamespace(status_code=403, url="https://cdn2.onlyfans.com/a.mp4?Policy=p&Signature=s&Key-Pair-Id=k")
    err = curl_transport.CurlHTTPError("403")
    err.response = resp
    err.request = SimpleNamespace(url=resp.url, headers={})
    assert sm.is_provided_exception_number(err, 403) is True
    assert sm.is_signed_cdn_forbidden(err) is True


def test_a_cut_off_error_reply_isnt_taken_for_its_status():
    """A libcurl error carries the reply it broke, whose status isn't why it failed."""
    err = curl_transport.CurlHTTPError("cut off")
    err.response = SimpleNamespace(status_code=403)
    err.code = 18
    assert sm.is_provided_exception_number(err, 403) is False
    err.code = 0
    assert sm.is_provided_exception_number(err, 403) is True


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_a_session_that_wont_close_doesnt_hide_the_error_in_the_block(kind, caplog):
    def broken():
        raise RuntimeError("close broke")

    async def broken_async():
        broken()

    async def use_async():
        client = curl_transport.CurlAsyncClient.__new__(curl_transport.CurlAsyncClient)
        client._session = SimpleNamespace(close=broken_async)
        client._override_sessions, client._retired_sessions = {}, []
        async with client:
            raise ValueError("the real error")

    def use_sync():
        client = curl_transport.CurlSyncClient.__new__(curl_transport.CurlSyncClient)
        client._session = SimpleNamespace(close=broken)
        client._proxy_sessions = {}
        with client:
            raise ValueError("the real error")

    with caplog.at_level("WARNING", logger="shared"), pytest.raises(ValueError, match="the real error"):
        asyncio.run(use_async()) if kind == "async" else use_sync()
    assert "close broke" in caplog.text


def test_build_timeout_does_not_cap_total_time_from_read_timeout():
    assert curl_transport._build_timeout(15, 300, None) == (15.0, 0)
    assert curl_transport._build_timeout(15, 300, 0) == (15.0, 0)
    assert curl_transport._build_timeout(15, 300, 600) == (15.0, 600.0)


def test_base_curl_opts_proxy_and_redirect_protocol_hardening():
    direct = curl_transport._base_curl_opts(None, 45)
    assert direct[curl_transport.CurlOpt.REDIR_PROTOCOLS_STR] == "http,https"
    assert direct[curl_transport.CurlOpt.NOPROXY] == "*"
    assert direct[curl_transport.CurlOpt.LOW_SPEED_LIMIT] == 1
    assert direct[curl_transport.CurlOpt.LOW_SPEED_TIME] == 45

    proxied = curl_transport._base_curl_opts("http://127.0.0.1:8080", None)
    assert proxied[curl_transport.CurlOpt.REDIR_PROTOCOLS_STR] == "http,https"
    assert curl_transport.CurlOpt.NOPROXY not in proxied


def test_validate_redirect_url_blocks_non_http_schemes():
    assert curl_transport._validate_redirect_url("https://onlyfans.com/a", "/b") == "https://onlyfans.com/b"
    with pytest.raises(curl_transport.CurlHTTPError, match="Unsupported redirect scheme"):
        curl_transport._validate_redirect_url("https://onlyfans.com/a", "file:///etc/passwd")
    with pytest.raises(curl_transport.CurlHTTPError, match="Unsupported redirect scheme"):
        curl_transport._validate_redirect_url("https://onlyfans.com/a", "ftp://example.com/x")


def test_recorded_headers_includes_cookies_for_cdn_403_detection():
    recorded = curl_transport._recorded_headers(
        {"User-Agent": "Test"},
        {"CloudFront-Policy": "p", "CloudFront-Signature": "s", "CloudFront-Key-Pair-Id": "k"},
    )
    assert "CloudFront-Policy=p" in recorded["Cookie"]
    resp = SimpleNamespace(status_code=403, url="https://cdn.fansly.com/seg.ts")
    err = curl_transport.CurlHTTPError("403")
    err.response = resp
    err.request = SimpleNamespace(url=resp.url, headers=recorded)
    assert sm.is_signed_cdn_forbidden(err) is True


def test_override_sessions_are_pooled_and_retired_on_fresh_connect(monkeypatch):
    created = []

    class _FakeAsyncSession:
        def __init__(self, **kw):
            self.kw = kw
            self.closed = False
            created.append(self)

        async def close(self):
            self.closed = True

    monkeypatch.setattr(curl_transport, "_make_async_session", lambda **kw: _FakeAsyncSession(**kw))

    async def exercise():
        async with curl_transport.CurlAsyncClient(
            max_clients=4, proxy=None, ssl_verify_off=True, read_timeout=30
        ) as client:
            s1 = client._get_override_session(["cdn2.onlyfans.com:443:198.51.100.2"], None)
            s2 = client._get_override_session(["cdn2.onlyfans.com:443:198.51.100.2"], None)
            assert s1 is s2
            client.mark_fresh_connect()
            s3 = client._get_override_session(["cdn2.onlyfans.com:443:198.51.100.2"], None)
            assert s3 is not s1

    asyncio.run(exercise())
    assert len(created) == 3  # base + initial override + post-refresh override
    assert all(s.closed for s in created)


def test_curl_error_classification_real_local_server(curl_env, monkeypatch):
    """Real local HTTP server errors under curl_transport classify cleanly via
    unavailable_message, failure_reason, and init.auth_status."""
    monkeypatch.setattr(sm, "_sleep", lambda s: None)
    monkeypatch.setattr(init.log, "traceback_", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(init.auth_requests, "get_request_auth", lambda: None)

    hold = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/429":
                self.send_response(429)
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif self.path == "/503":
                self.send_response(503)
                self.send_header("Content-Length", "15")
                self.end_headers()
                self.wfile.write(b"gateway trouble")
            elif self.path == "/401":
                self.send_response(401)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
            elif self.path == "/hang":
                hold.wait(timeout=5)
            elif self.path == "/cut":
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\npartial")
                self.wfile.flush()
                self.close_connection = True
            else:
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    # Reserve and immediately close a local port to provoke a real connection-refused error
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]

    def fetch_sync(url, total_timeout=None, connect_timeout=None):
        with sm.sessionManager(retries=1, wait_min=0, wait_max=0) as c:
            assert c._is_curl is True
            with c.requests(
                url=url,
                total_timeout=total_timeout,
                connect_timeout=connect_timeout,
            ) as r:
                return r.json_()

    try:
        # 429 -> UNAVAILABLE (rate limiting), naming host
        with pytest.raises(curl_transport.CurlHTTPError) as exc_429:
            fetch_sync(f"http://127.0.0.1:{port}/429")
        msg_429 = init.unavailable_message(exc_429.value)
        assert msg_429 == "127.0.0.1 is rate limiting requests. Try again later."
        assert auth_requests.failure_reason(exc_429.value) == "127.0.0.1 returned 429"

        # 503 (non-maintenance) -> UNAVAILABLE (server error), naming host
        with pytest.raises(curl_transport.CurlHTTPError) as exc_503:
            fetch_sync(f"http://127.0.0.1:{port}/503")
        msg_503 = init.unavailable_message(exc_503.value)
        assert msg_503 == "127.0.0.1 returned 503: the server had an error. Try again later."
        assert auth_requests.failure_reason(exc_503.value) == "127.0.0.1 returned 503"

        # 401 -> None from unavailable_message, so auth_status reports DOWN (rejected login)
        with pytest.raises(curl_transport.CurlHTTPError) as exc_401:
            fetch_sync(f"http://127.0.0.1:{port}/401")
        assert init.unavailable_message(exc_401.value) is None
        assert auth_requests.failure_reason(exc_401.value) == "127.0.0.1 returned 401"

        # Connection refused -> UNAVAILABLE (connection failed), naming host
        with pytest.raises(curl_transport.CurlError) as exc_conn:
            fetch_sync(f"http://127.0.0.1:{closed_port}/me", total_timeout=2)
        msg_conn = init.unavailable_message(exc_conn.value)
        assert msg_conn is not None
        assert msg_conn.startswith(
            "Couldn't reach 127.0.0.1 (connection failed). Check your connection or VPN."
        )
        assert auth_requests.failure_reason(exc_conn.value) == (
            "couldn't reach 127.0.0.1 (connection failed)"
        )

        # Timeout -> UNAVAILABLE (timed out), naming host
        with pytest.raises(curl_transport.CurlError) as exc_to:
            fetch_sync(
                f"http://127.0.0.1:{port}/hang",
                connect_timeout=0.2,
                total_timeout=0.2,
            )
        msg_to = init.unavailable_message(exc_to.value)
        assert msg_to == "Couldn't reach 127.0.0.1 (timed out). Check your connection or VPN."
        assert auth_requests.failure_reason(exc_to.value) == (
            "couldn't reach 127.0.0.1 (timed out)"
        )

        # Cut-off 200 body (IncompleteRead, subclass of CurlHTTPError with code=18)
        # -> UNAVAILABLE (connection failed), NOT None
        with pytest.raises(curl_transport.CurlError) as exc_cut:
            fetch_sync(f"http://127.0.0.1:{port}/cut")
        msg_cut = init.unavailable_message(exc_cut.value)
        assert msg_cut is not None
        assert msg_cut.startswith(
            "Couldn't reach 127.0.0.1 (connection failed). Check your connection or VPN."
        )
        assert auth_requests.failure_reason(exc_cut.value) == (
            "couldn't reach 127.0.0.1 (connection failed)"
        )

        # End-to-end auth_status: 503 / 429 / connection refused -> UNAVAILABLE; 401 -> DOWN
        for path, expected_status in (("/503", "UNAVAILABLE"), ("/429", "UNAVAILABLE"), ("/401", "DOWN")):
            monkeypatch.setattr(
                init.me,
                "scrape_user",
                lambda p=path: fetch_sync(f"http://127.0.0.1:{port}{p}"),
            )
            status, msg = init.auth_status()
            assert status == expected_status
            assert (msg is not None) == (expected_status == "UNAVAILABLE")

        monkeypatch.setattr(
            init.me,
            "scrape_user",
            lambda: fetch_sync(f"http://127.0.0.1:{closed_port}/me", total_timeout=2),
        )
        status, msg = init.auth_status()
        assert status == "UNAVAILABLE"
        assert "127.0.0.1" in msg
    finally:
        hold.set()
        server.shutdown()
        thread.join()
        server.server_close()


def test_download_limit_applies_under_curl_transport(curl_env, patch_settings):
    """download_session and metadata_session must throttle iter_chunked with
    LeakyBucket when OFSC_BROWSER_TRANSPORT=true."""
    limit = 64 * 1024  # 64 KiB/s
    body = b"x" * (2 * limit)  # 128 KiB -> ~1 s wait for second half

    async def run_for(session_cls, download_limit):
        patch_settings(
            download_limit=download_limit,
            ssl_verify="false",
            cached_disabled=True,
            anon=False,
            site="onlyfans",
        )
        async def handle_file(request):
            return web.Response(body=body)

        app = web.Application()
        app.router.add_get("/file", handle_file)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        acquired = []
        try:
            async with session_cls(retries=1, wait_min=0, wait_max=0) as c:
                assert c._is_curl is True
                real_acquire = c.leaky_bucket.acquire

                async def tracked_acquire(amount=1):
                    acquired.append(amount)
                    return await real_acquire(amount)

                c.leaky_bucket.acquire = tracked_acquire
                start = time.monotonic()
                received = 0
                async with c.requests_async(url=f"http://127.0.0.1:{port}/file") as r:
                    async for chunk in r.iter_chunked(16 * 1024):
                        received += len(chunk)
                elapsed = time.monotonic() - start
        finally:
            await runner.cleanup()
        return received, sum(acquired), elapsed

    # Throttled download_session
    received, total_acquired, elapsed = asyncio.run(run_for(download_session, limit))
    assert received == len(body)
    assert total_acquired == len(body)
    assert 0.7 < elapsed < 4.0, elapsed

    # metadata_session inherits download_session's throttle once (not twice)
    received, total_acquired, elapsed = asyncio.run(run_for(metadata_session, limit))
    assert received == len(body)
    assert total_acquired == len(body)
    assert 0.7 < elapsed < 4.0, elapsed

    # No limit is not slowed
    received, _, elapsed = asyncio.run(run_for(download_session, 0))
    assert received == len(body)
    assert elapsed < 0.7, elapsed


@pytest.mark.parametrize("cookie_header_name", ["Cookie", "cookie"])
def test_cross_host_redirect_strips_caller_cookie_async_and_sync(
    curl_env, monkeypatch, cookie_header_name
):
    """Caller-supplied Cookie headers (case-insensitive) must be stripped on
    cross-host redirects to unlisted hosts in both async and sync curl_transport,
    while preserving non-cookie caller headers (Range) and keeping Cookie on
    same-host redirects."""
    monkeypatch.setattr(sm, "_sleep", lambda s: None)
    real_getattr = of_env.getattr
    monkeypatch.setattr(
        of_env,
        "getattr",
        lambda key, default=None: (
            ["127.0.0.1"]
            if key == "MEDIA_HOST_SUFFIXES"
            else True
            if key == "BROWSER_TRANSPORT"
            else real_getattr(key, default)
        ),
    )
    host_allowlist._warned.clear()

    seen = []
    lock = threading.Lock()
    bases = {}

    def make_handler(name):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                with lock:
                    seen.append((name, self.path, {k.lower(): v for k, v in self.headers.items()}))
                if self.path == "/to-unlisted":
                    self.send_response(302)
                    self.send_header("Location", f"{bases['unlisted']}/landed")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path == "/to-same":
                    self.send_response(302)
                    self.send_header("Location", f"{bases['allowed']}/same-landed")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        return Handler

    servers = []
    threads = []
    try:
        for name in ("allowed", "unlisted"):
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), make_handler(name))
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            servers.append(srv)
            threads.append(t)
            host = "127.0.0.1" if name == "allowed" else "localhost"
            bases[name] = f"http://{host}:{srv.server_port}"

        class _Server6(http.server.ThreadingHTTPServer):
            address_family = socket.AF_INET6

        try:
            srv6 = _Server6(("::1", servers[1].server_port), make_handler("unlisted"))
            t6 = threading.Thread(target=srv6.serve_forever, daemon=True)
            t6.start()
            servers.append(srv6)
            threads.append(t6)
        except OSError:
            pass

        caller_headers = {
            "Range": "bytes=10-",
            cookie_header_name: "auth_id=1; sess=secret-cookie-val",
        }

        # 1. Async with OFSessionManager (login actions + caller Cookie)
        async def run_async():
            async with OFSessionManager(retries=1, wait_min=0, wait_max=0) as c:
                assert c._is_curl is True
                async with c.requests_async(
                    url=f"{bases['allowed']}/to-unlisted",
                    headers=dict(caller_headers),
                ) as r:
                    assert await r.text_() == "ok"
                async with c.requests_async(
                    url=f"{bases['allowed']}/to-same",
                    headers=dict(caller_headers),
                ) as r:
                    assert await r.text_() == "ok"
            # Also bare sessionManager with ONLY caller Cookie (no login actions)
            async with sm.sessionManager(retries=1, wait_min=0, wait_max=0) as c:
                async with c.requests_async(
                    url=f"{bases['allowed']}/to-unlisted",
                    headers=dict(caller_headers),
                ) as r:
                    assert await r.text_() == "ok"

        asyncio.run(run_async())

        # 2. Sync with OFSessionManager (login actions + caller Cookie) & bare sessionManager
        with OFSessionManager(retries=1, wait_min=0, wait_max=0) as c:
            assert c._is_curl is True
            with c.requests(
                url=f"{bases['allowed']}/to-unlisted",
                headers=dict(caller_headers),
            ) as r:
                assert r.text_() == "ok"
            with c.requests(
                url=f"{bases['allowed']}/to-same",
                headers=dict(caller_headers),
            ) as r:
                assert r.text_() == "ok"
        with sm.sessionManager(retries=1, wait_min=0, wait_max=0) as c:
            with c.requests(
                url=f"{bases['allowed']}/to-unlisted",
                headers=dict(caller_headers),
            ) as r:
                assert r.text_() == "ok"

        unlisted_hops = [hdrs for name, path, hdrs in seen if name == "unlisted" and path == "/landed"]
        assert len(unlisted_hops) == 4
        for hop in unlisted_hops:
            assert hop.get("range") == "bytes=10-"
            assert "cookie" not in hop
            assert "sign" not in hop
            assert "x-bc" not in hop

        same_hops = [hdrs for name, path, hdrs in seen if name == "allowed" and path == "/same-landed"]
        assert len(same_hops) == 2
        for hop in same_hops:
            assert "secret-cookie-val" in hop.get("cookie", "")
    finally:
        for srv in servers:
            srv.shutdown()
        for t in threads:
            t.join()
        for srv in servers:
            srv.server_close()


def test_sync_and_async_curl_proxy_forwarding_and_no_proxy(curl_env, monkeypatch):
    """Sync CurlSyncClient (and async CurlAsyncClient) forward system/env proxies
    via _system_proxy while respecting NO_PROXY and explicit OFSC_PROXY."""
    monkeypatch.setattr(sm, "_sleep", lambda s: None)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)

    proxy_seen = []
    direct_seen = []

    class ProxyHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            proxy_seen.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "5")
            self.end_headers()
            self.wfile.write(b"proxy")

        def log_message(self, *args):
            pass

    class DirectHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            direct_seen.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "6")
            self.end_headers()
            self.wfile.write(b"direct")

        def log_message(self, *args):
            pass

    proxy_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
    direct_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), DirectHandler)
    proxy_thread = threading.Thread(target=proxy_srv.serve_forever, daemon=True)
    direct_thread = threading.Thread(target=direct_srv.serve_forever, daemon=True)
    proxy_thread.start()
    direct_thread.start()
    proxy_addr = f"http://127.0.0.1:{proxy_srv.server_port}"
    direct_url = f"http://127.0.0.1:{direct_srv.server_port}/hello"
    remote_url = "http://proxy-check.invalid/list"

    try:
        # 1. Env HTTP_PROXY used by sync CurlSyncClient
        monkeypatch.setenv("http_proxy", proxy_addr)
        with sm.sessionManager(retries=1, wait_min=0, wait_max=0) as c:
            assert c._is_curl is True
            with c.requests(url=remote_url) as r:
                assert r.status == 200
                assert r.text_() == "proxy"
        assert proxy_seen == [remote_url]

        # 2. NO_PROXY bypasses HTTP_PROXY for matching host on sync CurlSyncClient
        proxy_seen.clear()
        monkeypatch.setenv("no_proxy", "127.0.0.1")
        with sm.sessionManager(retries=1, wait_min=0, wait_max=0) as c:
            with c.requests(url=direct_url) as r:
                assert r.status == 200
                assert r.text_() == "direct"
        assert proxy_seen == []
        assert direct_seen == ["/hello"]

        # 3. Explicit proxy= wins over env HTTP_PROXY
        proxy_seen.clear()
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
        monkeypatch.delenv("no_proxy", raising=False)
        with sm.sessionManager(retries=1, wait_min=0, wait_max=0, proxy=proxy_addr) as c:
            with c.requests(url=remote_url) as r:
                assert r.status == 200
                assert r.text_() == "proxy"
        assert proxy_seen == [remote_url]

        # 4. Async parity: HTTP_PROXY + NO_PROXY on CurlAsyncClient
        proxy_seen.clear()
        direct_seen.clear()
        monkeypatch.setenv("http_proxy", proxy_addr)
        monkeypatch.setenv("no_proxy", "127.0.0.1")

        async def run_async_proxy():
            async with sm.sessionManager(retries=1, wait_min=0, wait_max=0) as c:
                assert c._is_curl is True
                async with c.requests_async(url=remote_url) as r:
                    assert await r.text_() == "proxy"
                async with c.requests_async(url=direct_url) as r:
                    assert await r.text_() == "direct"

        asyncio.run(run_async_proxy())
        assert proxy_seen == [remote_url]
        assert direct_seen == ["/hello"]
    finally:
        proxy_srv.shutdown()
        direct_srv.shutdown()
        proxy_thread.join()
        direct_thread.join()
        proxy_srv.server_close()
        direct_srv.server_close()


def test_503_maintenance_aborts_with_unavailable_under_curl_transport(curl_env, monkeypatch):
    """503 with 'maintenance' body must abort immediately with SystemExit(UNAVAILABLE)
    without retrying in both async and sync curl_transport."""
    monkeypatch.setattr(sm, "_sleep", lambda s: None)
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            body = b"OnlyFans is under maintenance"
            self.send_response(503)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/api"

    try:
        # Async path
        async def run_async():
            async with sm.sessionManager(retries=3, wait_min=0, wait_max=0) as c:
                assert c._is_curl is True
                async with c.requests_async(url=url):
                    pass

        with pytest.raises(SystemExit) as async_exit:
            asyncio.run(run_async())
        assert async_exit.value.code == exit_status.UNAVAILABLE
        assert len(hits) == 1

        # Sync path
        with pytest.raises(SystemExit) as sync_exit:
            with sm.sessionManager(retries=3, wait_min=0, wait_max=0) as c:
                assert c._is_curl is True
                with c.requests(url=url):
                    pass
        assert sync_exit.value.code == exit_status.UNAVAILABLE
        assert len(hits) == 2
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.parametrize(
    "status, expected_method, expect_body",
    [
        (302, "GET", False),
        (303, "GET", False),
        (307, "POST", True),
        (308, "POST", True),
    ],
)
def test_redirect_post_method_and_body_semantics_under_curl_transport(
    curl_env, monkeypatch, status, expected_method, expect_body
):
    """Under curl_transport (manual redirect loop), 302/303 convert POST->GET and
    drop body/Content-Type, while 307/308 preserve POST and body in both async and sync."""
    monkeypatch.setattr(sm, "_sleep", lambda s: None)
    real_getattr = of_env.getattr
    monkeypatch.setattr(
        of_env,
        "getattr",
        lambda key, default=None: (
            ["127.0.0.1"]
            if key == "MEDIA_HOST_SUFFIXES"
            else True
            if key == "BROWSER_TRANSPORT"
            else real_getattr(key, default)
        ),
    )

    landed = []
    lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        def _handle(self, method):
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(length) if length else b""
            if self.path == "/redir":
                self.send_response(status)
                self.send_header("Location", "/target")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            with lock:
                landed.append((method, body, {k.lower(): v for k, v in self.headers.items()}))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def do_POST(self):
            self._handle("POST")

        def do_GET(self):
            self._handle("GET")

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/redir"
    payload = {"hello": "world"}

    try:
        async def run_async():
            async with OFSessionManager(retries=1, wait_min=0, wait_max=0) as c:
                assert c._is_curl is True
                async with c.requests_async(url=url, method="post", json=payload) as r:
                    assert await r.text_() == "ok"

        asyncio.run(run_async())

        with OFSessionManager(retries=1, wait_min=0, wait_max=0) as c:
            assert c._is_curl is True
            with c.requests(url=url, method="post", json=payload) as r:
                assert r.text_() == "ok"

        assert len(landed) == 2
        for method, body, hdrs in landed:
            assert method == expected_method
            if expect_body:
                assert json.loads(body.decode("utf-8")) == payload
            else:
                assert body == b""
                assert "content-type" not in hdrs
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_curl_sync_client_exit_closes_all_sessions_even_if_one_raises():
    from ofscraper.managers.sessionmanager.curl_transport import CurlSyncClient

    closed = []

    class FakeSession:
        def __init__(self, name, fail=False):
            self.name = name
            self.fail = fail

        def close(self):
            closed.append(self.name)
            if self.fail:
                raise RuntimeError(f"boom {self.name}")

    client = CurlSyncClient.__new__(CurlSyncClient)
    client._session = FakeSession("main", fail=True)
    client._proxy_sessions = {
        "http://p1": FakeSession("p1"),
        "http://p2": FakeSession("p2"),
    }

    with pytest.raises(RuntimeError, match="boom main"):
        client.__exit__(None, None, None)

    assert closed == ["main", "p1", "p2"]
    assert client._session is None
    assert client._proxy_sessions == {}


def test_curl_async_client_aexit_closes_all_sessions_even_if_one_raises():
    from ofscraper.managers.sessionmanager.curl_transport import CurlAsyncClient

    closed = []

    class FakeAsyncSession:
        def __init__(self, name, fail=False):
            self.name = name
            self.fail = fail

        async def close(self):
            closed.append(self.name)
            if self.fail:
                raise RuntimeError(f"boom {self.name}")

    client = CurlAsyncClient.__new__(CurlAsyncClient)
    client._session = FakeAsyncSession("main", fail=True)
    client._override_sessions = {"host": FakeAsyncSession("override")}
    client._retired_sessions = [FakeAsyncSession("retired")]

    with pytest.raises(RuntimeError, match="boom main"):
        asyncio.run(client.__aexit__(None, None, None))

    assert closed == ["main", "override", "retired"]
    assert client._session is None
    assert client._override_sessions == {}
    assert client._retired_sessions == []


def test_resolve_overrides_ipv6_failed_lookup_and_plain_http_port(monkeypatch):
    def lookup(host, port, type=0):
        return [
            (socket.AF_INET, type, 6, "", ("198.51.100.1", port)),
            (socket.AF_INET6, type, 6, "", ("2001:db8::1", port, 0, 0)),
        ]

    def no_lookup(host, port, type=0):
        raise OSError("no such host")

    refusing.reset()
    try:
        refusing._refusing["cdn2.onlyfans.com"] = {"198.51.100.1"}
        monkeypatch.setattr(curl_transport, "_getaddrinfo", lookup)
        assert curl_transport.resolve_overrides("http://cdn2.onlyfans.com/a.jpg") == [
            "cdn2.onlyfans.com:80:[2001:db8::1]"
        ]
        monkeypatch.setattr(curl_transport, "_getaddrinfo", no_lookup)
        assert curl_transport.resolve_overrides("https://cdn2.onlyfans.com/a.jpg") == []
    finally:
        refusing.reset()


@pytest.fixture
def curl_server():
    """A local server; returns (its address, the paths it was asked for)."""
    asked = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            if self.path == "/cut":
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\npartial")
                self.close_connection = True
                return
            location = {"/loop": "/loop", "/file": "file:///etc/hosts", "/hop": "/body"}.get(self.path)
            body = b"" if location else b"0123456789"
            self.send_response(302 if location else 200)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", asked
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture
def curl_sessions(monkeypatch):
    """Every async curl session made, each with whether it was closed."""
    made = []
    real = curl_transport._make_async_session

    def make(**kwargs):
        session = real(**kwargs)
        entry = SimpleNamespace(closed=False)
        close = session.close

        async def closing():
            entry.closed = True
            await close()

        session.close = closing
        made.append(entry)
        return session

    monkeypatch.setattr(curl_transport, "_make_async_session", make)
    return made


def _async_client():
    return curl_transport.CurlAsyncClient(max_clients=2, proxy=None, ssl_verify_off=True, read_timeout=10)


# a login header with guard_redirects makes the client follow redirects itself
GUARDED = {"headers": {"sign": "made-up"}, "login_headers": ("sign",), "guard_redirects": True}


def test_response_bodies_can_be_read_in_pieces(curl_server):
    base, _ = curl_server

    async def read_async():
        async with _async_client() as client:
            r = await client.request("get", f"{base}/body")
            assert r.eof() is False
            pieces = [piece async for piece in r.iter_chunks()]
            assert b"".join(data for data, _ in pieces) == b"0123456789"
            assert all(end is True for _, end in pieces)
            assert r.eof() is True
            await r.aclose()

            # a body already read is given again, in the size asked for
            r = await client.request("get", f"{base}/body")
            assert await r.read_() == b"0123456789"
            assert [piece async for piece in r.iter_chunked(4)] == [b"0123", b"4567", b"89"]
            await r.aclose()

    asyncio.run(read_async())

    with curl_transport.CurlSyncClient(proxy=None, ssl_verify_off=True) as client:
        r = client.request("get", f"{base}/body")
        assert list(r.iter_chunked(4)) == [b"0123", b"4567", b"89"]
        r.close()


@pytest.mark.parametrize("how", ["read", "pieces"])
def test_a_body_cut_off_midway_raises_with_the_request_attached(curl_server, how):
    base, _ = curl_server

    async def run():
        async with _async_client() as client:
            r = await client.request("get", f"{base}/cut", headers={"Range": "bytes=0-"})
            with pytest.raises(curl_transport.CurlError) as caught:
                if how == "read":
                    await r.read_()
                else:
                    async for _ in r.iter_chunked():
                        pass
            assert r.eof() is False
            await r.aclose()
        return caught.value

    err = asyncio.run(run())
    assert err.request.url == f"{base}/cut"
    assert err.request.headers == {"Range": "bytes=0-"}
    # a cut-off 200 is a failed transfer, not an HTTP error
    assert curl_transport.http_status(err) is None


def test_a_fresh_connection_is_used_once_and_closed_with_its_response(curl_server, curl_sessions):
    base, _ = curl_server

    async def run():
        async with _async_client() as client:
            client.mark_fresh_connect()
            r = await client.request("get", f"{base}/body")
            assert [s.closed for s in curl_sessions] == [False, False]
            assert await r.read_() == b"0123456789"
            await r.aclose()
            assert [s.closed for s in curl_sessions] == [False, True]

            r = await client.request("get", f"{base}/body")
            await r.aclose()
            assert len(curl_sessions) == 2

    asyncio.run(run())
    assert all(s.closed for s in curl_sessions)


def test_a_fresh_connection_follows_a_guarded_redirect(curl_server, curl_sessions):
    base, asked = curl_server

    async def run():
        async with _async_client() as client:
            client.mark_fresh_connect()
            r = await client.request("get", f"{base}/hop", **GUARDED)
            assert await r.read_() == b"0123456789"
            # the redirect's own connection is done with already
            assert [s.closed for s in curl_sessions] == [False, True]
            await r.aclose()

    asyncio.run(run())
    assert asked == ["/hop", "/body"]


@pytest.mark.parametrize("fresh", [True, False])
def test_a_refused_connection_is_closed_and_names_the_request(curl_sessions, fresh):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{free.getsockname()[1]}/gone"

        async def run():
            async with _async_client() as client:
                if fresh:
                    client.mark_fresh_connect()
                with pytest.raises(curl_transport.CurlError) as caught:
                    await client.request("get", url, headers={"Range": "bytes=0-"}, connect_timeout=5)
                # only the base session is left open
                assert [s.closed for s in curl_sessions] == ([False, True] if fresh else [False])
            return caught.value

        err = asyncio.run(run())
    assert err.request.url == url
    assert err.request.headers == {"Range": "bytes=0-"}


@pytest.mark.parametrize("client", ["async", "async fresh", "sync"])
@pytest.mark.parametrize(
    "path, message, requests",
    [
        ("/loop", "Exceeded 10 redirects", curl_transport.MAX_REDIRECTS + 1),
        ("/file", "Unsupported redirect scheme: file", 1),
    ],
)
def test_guarded_redirects_stop_at_a_loop_or_a_local_file(
    curl_server, curl_sessions, client, path, message, requests
):
    base, asked = curl_server

    async def run_async():
        async with _async_client() as c:
            if client == "async fresh":
                c.mark_fresh_connect()
            await c.request("get", f"{base}{path}", **GUARDED)

    with pytest.raises(curl_transport.CurlHTTPError, match=message) as caught:
        if client == "sync":
            with curl_transport.CurlSyncClient(proxy=None, ssl_verify_off=True) as c:
                c.request("get", f"{base}{path}", **GUARDED)
        else:
            asyncio.run(run_async())

    assert asked == [path] * requests
    assert caught.value.request.url == f"{base}{path}"
    assert all(s.closed for s in curl_sessions)


def test_profile_lookups_survive_a_curl_error(monkeypatch):
    """The ad check and the unchanged-creator check go on without the profile."""
    import ofscraper.data.api.common.unchanged as unchanged
    import ofscraper.data.api.profile as profile

    def dropped(*_a, **_k):
        raise curl_transport.CurlError("dropped")

    monkeypatch.setattr(profile, "scrape_profile", dropped)
    profile._todays_profile.cache_clear()
    try:
        assert profile._todays_profile("a_creator", 1) == {}
    finally:
        profile._todays_profile.cache_clear()
    assert asyncio.run(unchanged._profile(SimpleNamespace(requests_async=dropped), 1)) is None
