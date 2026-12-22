"""Async requests (the creator list, scans, downloads) go through the proxy
the system sets, as the sync ones (the login check) always did (httpx)."""

import asyncio
import http.server
import threading
import urllib.request
from types import SimpleNamespace

import pytest

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.utils.settings as settings
from ofscraper.managers.sessionmanager.sessionmanager import sessionManager

URL = "http://proxy-check.invalid/list"


class Log:
    def __getattr__(self, name):
        return lambda *a, **k: None


@pytest.fixture
def proxy(monkeypatch):
    """A real proxy that answers every request itself and keeps what it saw."""
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization"), self.headers.get("Proxy-Authorization")))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    monkeypatch.setattr(
        settings, "get_settings", lambda: SimpleNamespace(ssl_verify="false", cached_disabled=True)
    )
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield SimpleNamespace(address=f"127.0.0.1:{server.server_port}", seen=seen)
    server.shutdown()
    thread.join()
    server.server_close()


def get(url=URL, **kwargs):
    async def go():
        async with sessionManager(retries=1, wait_min=0, wait_max=0, log=Log(), **kwargs) as c:
            async with c.requests_async(url=url) as r:
                return r.status

    return asyncio.run(go())


@pytest.mark.parametrize("prefix", ["http://", ""], ids=["link", "address only"])
def test_an_async_request_uses_the_environments_proxy(proxy, monkeypatch, prefix):
    monkeypatch.setenv("http_proxy", prefix + proxy.address)
    assert get() == 200
    assert [path for path, *_ in proxy.seen] == [URL]


def test_an_async_request_uses_the_windows_or_macos_setting(proxy, monkeypatch):
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"http": f"http://{proxy.address}"})
    assert get() == 200
    assert len(proxy.seen) == 1


def test_a_host_left_out_of_the_system_proxy_is_asked_directly(proxy, monkeypatch):
    monkeypatch.setenv("http_proxy", f"http://{proxy.address}")
    monkeypatch.setenv("no_proxy", "proxy-check.invalid")
    with pytest.raises(Exception):
        get()
    assert proxy.seen == []


def test_ofsc_proxy_wins_over_the_systems(proxy, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    assert get(proxy=f"http://{proxy.address}") == 200
    assert len(proxy.seen) == 1


def test_a_login_in_netrc_isnt_sent(proxy, monkeypatch, tmp_path):
    """Why aiohttp's own trust_env isn't used: it also reads this file."""
    netrc = tmp_path / "netrc"
    netrc.write_text("default login someone password secret\n")
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    monkeypatch.setenv("http_proxy", f"http://{proxy.address}")
    assert get() == 200
    assert proxy.seen == [(URL, None, None)]


def test_a_socks_proxy_is_left_alone(proxy, monkeypatch):
    """aiohttp can't use one: the request goes out as it did before."""
    monkeypatch.setenv("http_proxy", "socks5://127.0.0.1:9")
    monkeypatch.setenv("no_proxy", "")
    assert get(f"http://{proxy.address}/list") == 200
    assert [path for path, *_ in proxy.seen] == ["/list"]
