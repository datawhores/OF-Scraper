"""Browser-impersonating HTTP/2 + TLS transport backed by curl_cffi (#945).

Enabled when ``OFSC_BROWSER_TRANSPORT=true`` (off by default). Replaces the
session's aiohttp / httpx client with ``curl_cffi`` impersonating the TLS
ClientHello (JA3/JA4, cipher order, GREASE, ALPN ``h2``) and HTTP/2 SETTINGS
of the browser named by ``user_agent`` in ``auth.json``.

Preserves:
- ``#620`` refused CDN address avoidance (``refusing.without`` + ``CurlOpt.RESOLVE``
  and ``CurlOpt.FRESH_CONNECT`` on retry after leaving an address, plus ``came_from``
  populated from ``CurlInfo.PRIMARY_IP``)
- ``#636`` stalled-socket detection via ``CurlOpt.LOW_SPEED_LIMIT`` /
  ``CurlOpt.LOW_SPEED_TIME``
- ``host_allowlist`` redirect login-guard (manual hop loop stripping login
  headers and cookies if a redirect leaves allowed OnlyFans domains)
- ``ssl_verify`` off (``verify=False``) vs verified (``certifi.where()``)
- ``default_headers=False`` so OF-Scraper controls all HTTP headers directly
"""

from __future__ import annotations

import json as json_lib
import logging
import re
import socket
import sys
import warnings
from types import SimpleNamespace
from typing import Any
from urllib.parse import urljoin, urlsplit

import certifi
from yarl import URL

try:
    from curl_cffi import CurlECode, CurlInfo, CurlOpt
    from curl_cffi import CurlError as _RealCurlError
    from curl_cffi.aio import CurlCffiWarning
    from curl_cffi.requests import AsyncSession, Session
    from curl_cffi.requests.exceptions import (
        CertificateVerifyError as _RealCurlCertificateVerifyError,
    )
    from curl_cffi.requests.exceptions import HTTPError as _RealCurlHTTPError
    from curl_cffi.requests.exceptions import ProxyError as _RealCurlProxyError
    from curl_cffi.requests.exceptions import Timeout as _RealCurlTimeout

    CurlError: type[Exception] = _RealCurlError
    CurlCertificateVerifyError: type[Exception] = _RealCurlCertificateVerifyError
    CurlHTTPError: type[Exception] = _RealCurlHTTPError
    CurlProxyError: type[Exception] = _RealCurlProxyError
    CurlTimeout: type[Exception] = _RealCurlTimeout
    _HAS_CURL_CFFI = True
except ImportError:  # pragma: no cover - optional when OFSC_BROWSER_TRANSPORT is off
    class _FallbackCurlError(Exception):
        """Placeholder when curl_cffi is not installed."""

    class _FallbackCurlHTTPError(_FallbackCurlError):
        """Placeholder when curl_cffi is not installed."""

    class _FallbackCurlTimeout(_FallbackCurlError):
        """Placeholder when curl_cffi is not installed."""

    class _FallbackCurlCertificateVerifyError(_FallbackCurlError):
        """Placeholder when curl_cffi is not installed."""

    class _FallbackCurlProxyError(_FallbackCurlError):
        """Placeholder when curl_cffi is not installed."""

    CurlError = _FallbackCurlError
    CurlHTTPError = _FallbackCurlHTTPError
    CurlTimeout = _FallbackCurlTimeout
    CurlCertificateVerifyError = _FallbackCurlCertificateVerifyError
    CurlProxyError = _FallbackCurlProxyError
    CurlECode = None  # type: ignore[assignment]
    CurlInfo = None  # type: ignore[assignment]
    CurlOpt = None  # type: ignore[assignment]
    CurlCffiWarning = UserWarning  # type: ignore[assignment,misc]
    AsyncSession = None  # type: ignore[assignment]
    Session = None  # type: ignore[assignment]
    _HAS_CURL_CFFI = False

import ofscraper.managers.sessionmanager.refusing as refusing
import ofscraper.utils.host_allowlist as host_allowlist
import ofscraper.utils.of_env.of_env as of_env


def _require_curl_cffi() -> None:
    if not _HAS_CURL_CFFI:
        raise RuntimeError(
            "OFSC_BROWSER_TRANSPORT requires curl-cffi. Install it with: pip install curl-cffi"
        )

log = logging.getLogger("shared")
# module-owned seam so tests don't patch stdlib socket.getaddrinfo
_getaddrinfo = socket.getaddrinfo

# Supported impersonation targets in curl_cffi 0.18.0, ordered ascending by major version
_CHROME_DESKTOP = (
    (99, "chrome99"),
    (100, "chrome100"),
    (101, "chrome101"),
    (104, "chrome104"),
    (107, "chrome107"),
    (110, "chrome110"),
    (116, "chrome116"),
    (119, "chrome119"),
    (120, "chrome120"),
    (123, "chrome123"),
    (124, "chrome124"),
    (131, "chrome131"),
    (133, "chrome133a"),
    (136, "chrome136"),
    (142, "chrome142"),
    (145, "chrome145"),
    (146, "chrome146"),
    (150, "chrome150"),
    (151, "chrome151"),
    (152, "chrome152"),
    (154, "chrome154"),
)
_CHROME_MACOS = (
    (151, "chrome151_macos"),
    (152, "chrome152_macos"),
)
_CHROME_ANDROID = (
    (99, "chrome99_android"),
    (131, "chrome131_android"),
)
_EDGE_LEGACY = (
    (99, "edge99"),
    (101, "edge101"),
)
_FIREFOX = (
    (133, "firefox133"),
    (135, "firefox135"),
    (144, "firefox144"),
    (147, "firefox147"),
    (153, "firefox153"),
    (154, "firefox154"),
    (155, "firefox155"),
    (160, "firefox160"),
)
_SAFARI_DESKTOP = (
    (15, "safari155"),
    (17, "safari170"),
    (18, "safari184"),
    (26, "safari260"),
    (27, "safari270"),
)
_SAFARI_IOS = (
    (17, "safari172_ios"),
    (18, "safari184_ios"),
    (26, "safari260_ios"),
    (27, "safari270_ios"),
)

DEFAULT_IMPERSONATE = "chrome154"
MAX_REDIRECTS = 10
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def enabled() -> bool:
    """True when the curl_cffi browser transport is opted in."""
    return bool(of_env.getattr("BROWSER_TRANSPORT"))


def _nearest(table: tuple[tuple[int, str], ...], major: int) -> str:
    chosen = table[0][1]
    for ver, name in table:
        if ver <= major:
            chosen = name
        else:
            break
    return chosen


def impersonate_target(user_agent: str | None) -> str:
    """Pick the closest curl_cffi TLS/HTTP2 impersonation target for ``user_agent``."""
    ua = user_agent or ""
    if not ua:
        return DEFAULT_IMPERSONATE

    ff = re.search(r"\bFirefox/(\d+)", ua)
    if ff:
        return _nearest(_FIREFOX, int(ff.group(1)))

    edge = re.search(r"\bEdg/(\d+)", ua)
    if edge:
        major = int(edge.group(1))
        # Modern Edge uses Chromium's BoringSSL + HTTP/2 stack directly
        if major < 110:
            return _nearest(_EDGE_LEGACY, major)
        return _nearest(_CHROME_DESKTOP, major)

    chrome = re.search(r"\bChrome/(\d+)", ua)
    if chrome:
        major = int(chrome.group(1))
        if "Android" in ua or " Mobile " in ua:
            return _nearest(_CHROME_ANDROID, major)
        if "Macintosh" in ua and major >= 151:
            return _nearest(_CHROME_MACOS, major)
        return _nearest(_CHROME_DESKTOP, major)

    safari = re.search(r"\bVersion/(\d+).*?\bSafari/", ua)
    if safari:
        major = int(safari.group(1))
        if any(tok in ua for tok in ("iPhone", "iPad", "Mobile/")):
            return _nearest(_SAFARI_IOS, major)
        return _nearest(_SAFARI_DESKTOP, major)

    return DEFAULT_IMPERSONATE


def _peer_ip(resp) -> str | None:
    curl = getattr(resp, "curl", None)
    if curl is None:
        return None
    try:
        raw = curl.getinfo(CurlInfo.PRIMARY_IP)
    except (CurlError, AttributeError, OSError, TypeError, ValueError):
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("ascii", "ignore")
    return str(raw) if raw else None


def resolve_overrides(url: str) -> list[str]:
    """Return ``CURLOPT_RESOLVE`` entries excluding refused CDN IPs (#620)."""
    parts = urlsplit(str(url))
    host = parts.hostname
    if not host or host not in refusing._refusing:
        return []
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = _getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return []
    candidates = []
    seen = set()
    for info in infos:
        ip = info[4][0]
        if ip not in seen:
            seen.add(ip)
            candidates.append({"host": ip})
    allowed = refusing.without(host, candidates)
    if not allowed or len(allowed) == len(candidates):
        return []
    ips = ",".join(
        f"[{a['host']}]" if ":" in a["host"] else a["host"] for a in allowed
    )
    return [f"{host}:{port}:{ips}"]


def _build_timeout(connect_timeout, read_timeout, total_timeout):
    conn = float(connect_timeout) if connect_timeout else 30.0
    if total_timeout:
        return (conn, float(total_timeout))
    # 0 = unlimited total transfer time in libcurl; read stalls are enforced
    # by CURLOPT_LOW_SPEED_LIMIT / CURLOPT_LOW_SPEED_TIME (#636).
    return (conn, 0)


def _base_curl_opts(proxy: str | None, read_timeout: float | None) -> dict:
    opts: dict = {CurlOpt.REDIR_PROTOCOLS_STR: "http,https"}
    if not proxy:
        # Prevent libcurl from falling back to HTTP_PROXY/HTTPS_PROXY env vars
        # for direct or NO_PROXY requests.
        opts[CurlOpt.NOPROXY] = "*"
    if read_timeout and read_timeout > 0:
        # Abort dead/stalled kept-alive sockets (#636)
        opts[CurlOpt.LOW_SPEED_LIMIT] = 1
        opts[CurlOpt.LOW_SPEED_TIME] = max(1, int(read_timeout))
    return opts


def _curl_options(url: str, fresh_connect: bool) -> dict:
    opts = {}
    if fresh_connect:
        opts[CurlOpt.FRESH_CONNECT] = 1
    overrides = resolve_overrides(url)
    if overrides:
        opts[CurlOpt.RESOLVE] = overrides
    return opts


def _strip_headers(headers: dict | None, names) -> dict:
    if not headers:
        return {}
    drop = {n.lower() for n in names}
    return {k: v for k, v in headers.items() if k.lower() not in drop}


def _recorded_headers(headers: dict | None, cookies: dict | None) -> dict:
    recorded = dict(headers or {})
    if cookies and not any(k.lower() == "cookie" for k in recorded):
        recorded["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    return recorded


def _raise_close_error(error: Exception | None, exc_type) -> None:
    """Raise what closing a session raised; only log it when the block already
    ended with an error, which it would hide."""
    if error is None:
        return
    if exc_type is None:
        raise error
    log.warning(f"Closing a browser transport session failed: {type(error).__name__}: {error}")


def http_status(err: BaseException) -> int | None:
    """Return the HTTP error status (>= 400) for a curl_cffi HTTP status error,
    else None. Libcurl transport errors (code != 0, e.g. IncompleteRead on a
    cut-off 200 body) return None so callers treat them as transport failures."""
    if not isinstance(err, CurlHTTPError):
        return None
    if getattr(err, "code", 0):
        return None
    resp = getattr(err, "response", None)
    status = getattr(resp, "status_code", None) if resp is not None else None
    return status if isinstance(status, int) and status >= 400 else None


def is_timeout_error(err: BaseException) -> bool:
    """True when ``err`` is a curl_cffi timeout error."""
    if isinstance(err, CurlTimeout):
        return True
    if not isinstance(err, CurlError):
        return False
    timeout_code = int(CurlECode.OPERATION_TIMEDOUT) if CurlECode is not None else 28
    return getattr(err, "code", None) == timeout_code


def _attach_request_meta(err, url, sent_headers) -> None:
    if getattr(err, "request", None) is None:
        err.request = SimpleNamespace(url=str(url), headers=dict(sent_headers or {}))


def _redirect_drop_list(
    login_headers, headers: dict | None, cookies: dict | None
) -> tuple[str, ...]:
    drop: list[str] = list(login_headers or ())
    has_cookie = bool(cookies) or any(k.lower() == "cookie" for k in (headers or {}))
    if has_cookie and not any(k.lower() == "cookie" for k in drop):
        drop.append("cookie")
    return tuple(drop)


def _validate_redirect_url(cur_url: str, location: str) -> str:
    target = urljoin(cur_url, location)
    scheme = urlsplit(target).scheme.lower()
    if scheme not in ("http", "https"):
        raise CurlHTTPError(f"Unsupported redirect scheme: {scheme}")
    return target


def _wrap_http_error(resp, url, sent_headers):
    try:
        resp.raise_for_status()
    except CurlHTTPError as err:
        err.response = resp
        err.request = SimpleNamespace(url=str(url), headers=dict(sent_headers or {}))
        raise


def _make_async_session(**kwargs) -> AsyncSession:
    session = AsyncSession(**kwargs)
    if sys.platform == "win32":
        # On Windows' default ProactorEventLoop, curl_cffi registers a helper
        # selector thread lazily on first access to session.acurl and emits a
        # CurlCffiWarning; trigger it here under catch_warnings so stderr and
        # filterwarnings=["error"] stay clean.
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=CurlCffiWarning)
            _ = session.acurl
    return session


class _CurlAsyncResponse:
    """Normalizes a streaming ``curl_cffi`` async response to ``sessionManager``'s contract."""

    def __init__(self, resp, sent_headers, owner: AsyncSession | None = None):
        self._resp = resp
        self._owner = owner
        self.status = resp.status_code
        self.status_code = resp.status_code
        self.ok = 200 <= resp.status_code < 400
        self.headers = resp.headers
        self.url = URL(str(resp.url))
        self.came_over = None
        self.came_from = _peer_ip(resp)
        self.request = SimpleNamespace(
            url=str(resp.url),
            headers=dict(sent_headers or {}),
        )
        self._body: bytes | None = None
        self._eof = False

    async def read_(self) -> bytes:
        if self._body is None:
            try:
                self._body = await self._resp.acontent()
            except CurlError as err:
                _attach_request_meta(err, self.url, self.request.headers)
                raise
            self._eof = True
        return self._body

    async def text_(self) -> str:
        raw = await self.read_()
        encoding = getattr(self._resp, "encoding", None) or "utf-8"
        return raw.decode(encoding, errors="replace")

    async def json_(self):
        return json_lib.loads(await self.read_())

    async def iter_chunked(self, size: int = 8192):
        if self._body is not None:
            for idx in range(0, len(self._body), size):
                yield self._body[idx : idx + size]
            self._eof = True
            return
        try:
            async for chunk in self._resp.aiter_content():
                if chunk:
                    yield chunk
        except CurlError as err:
            _attach_request_meta(err, self.url, self.request.headers)
            raise
        self._eof = True

    async def iter_chunks(self):
        async for chunk in self.iter_chunked(65536):
            yield chunk, True

    def eof(self) -> bool:
        return self._eof

    def raise_for_status(self):
        _wrap_http_error(self._resp, self.url, self.request.headers)

    def close(self):
        self._resp.close()

    async def aclose(self):
        try:
            await self._resp.aclose()
        finally:
            if self._owner is not None:
                owner = self._owner
                self._owner = None
                await owner.close()

    def release(self):
        self._resp.close()


class _CurlSyncResponse:
    """Normalizes a ``curl_cffi`` sync response to ``sessionManager``'s contract."""

    def __init__(self, resp, sent_headers):
        self._resp = resp
        self.status = resp.status_code
        self.status_code = resp.status_code
        self.ok = 200 <= resp.status_code < 400
        self.headers = resp.headers
        self.url = URL(str(resp.url))
        self.came_over = None
        self.came_from = _peer_ip(resp)
        self.request = SimpleNamespace(
            url=str(resp.url),
            headers=dict(sent_headers or {}),
        )
        self._body: bytes | None = None

    def read_(self) -> bytes:
        if self._body is None:
            try:
                self._body = self._resp.content
            except CurlError as err:
                _attach_request_meta(err, self.url, self.request.headers)
                raise
        return self._body

    def text_(self) -> str:
        raw = self.read_()
        encoding = getattr(self._resp, "encoding", None) or "utf-8"
        return raw.decode(encoding, errors="replace")

    def json_(self):
        return json_lib.loads(self.read_())

    def iter_chunked(self, size: int = 8192):
        data = self.read_()
        for idx in range(0, len(data), size):
            yield data[idx : idx + size]

    def raise_for_status(self):
        _wrap_http_error(self._resp, self.url, self.request.headers)

    def close(self):
        self._resp.close()


def _verify_arg(ssl_verify_off: bool):
    return False if ssl_verify_off else certifi.where()


class CurlAsyncClient:
    """Wrapper around ``curl_cffi.requests.AsyncSession`` for ``sessionManager``."""

    def __init__(
        self,
        *,
        max_clients: int,
        proxy: str | None,
        ssl_verify_off: bool,
        read_timeout: float | None = None,
    ):
        _require_curl_cffi()
        self._max_clients = max_clients
        self._proxy = proxy
        self._verify = _verify_arg(ssl_verify_off)
        self._read_timeout = read_timeout
        self._session: AsyncSession | None = None
        self._override_sessions: dict[tuple[tuple[str, ...], str | None], AsyncSession] = {}
        self._retired_sessions: list[AsyncSession] = []
        self._fresh_next = False

    def _base_opts(self, proxy: str | None = None) -> dict:
        return _base_curl_opts(proxy, self._read_timeout)

    def _ensure(self) -> AsyncSession:
        if self._session is None:
            opts = self._base_opts(self._proxy)
            self._session = _make_async_session(
                max_clients=self._max_clients,
                default_headers=False,
                verify=self._verify,
                proxy=self._proxy,
                trust_env=False,
                discard_cookies=True,
                curl_options=opts,
            )
        return self._session

    def _get_override_session(
        self, overrides: list[str], effective_proxy: str | None
    ) -> AsyncSession:
        key = (tuple(overrides), effective_proxy)
        cached = self._override_sessions.get(key)
        if cached is None:
            opts = {**self._base_opts(effective_proxy), CurlOpt.RESOLVE: overrides}
            cached = _make_async_session(
                max_clients=self._max_clients,
                default_headers=False,
                verify=self._verify,
                proxy=effective_proxy,
                trust_env=False,
                discard_cookies=True,
                curl_options=opts,
            )
            self._override_sessions[key] = cached
        return cached

    def mark_fresh_connect(self):
        self._fresh_next = True
        if self._override_sessions:
            self._retired_sessions.extend(self._override_sessions.values())
            self._override_sessions.clear()

    async def __aenter__(self):
        self._ensure()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        sessions: list[AsyncSession] = []
        if self._session is not None:
            sessions.append(self._session)
            self._session = None
        if self._override_sessions:
            sessions.extend(self._override_sessions.values())
            self._override_sessions.clear()
        if self._retired_sessions:
            sessions.extend(self._retired_sessions)
            self._retired_sessions.clear()
        first_error = None
        for session in sessions:
            try:
                await session.close()
            except Exception as exc:  # noqa: BLE001
                if first_error is None:
                    first_error = exc
        _raise_close_error(first_error, exc_type)

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict | None = None,
        cookies: dict | None = None,
        params=None,
        json=None,
        data=None,
        proxy: str | None = None,
        allow_redirects: bool = True,
        login_headers=(),
        guard_redirects: bool = False,
        connect_timeout=None,
        read_timeout=None,
        total_timeout=None,
    ) -> _CurlAsyncResponse:
        session = self._ensure()
        ua = (headers or {}).get("user-agent") or (headers or {}).get("User-Agent")
        target = impersonate_target(ua)
        timeout = _build_timeout(connect_timeout, read_timeout, total_timeout)
        drop_list = _redirect_drop_list(login_headers, headers, cookies)
        manual_redirects = bool(allow_redirects and guard_redirects and drop_list)
        to_drop = (
            host_allowlist._login_to_drop(url, drop_list)
            if manual_redirects
            else None
        )

        cur_url = str(url)
        cur_method = method.upper()
        cur_headers = dict(headers or {})
        cur_cookies = dict(cookies) if cookies else None
        cur_params = params
        cur_json = json
        cur_data = data
        hops = 0

        while True:
            fresh = self._fresh_next
            self._fresh_next = False
            effective_proxy = proxy if proxy is not None else self._proxy
            overrides = resolve_overrides(cur_url)
            req_kwargs = dict(
                headers=cur_headers,
                cookies=cur_cookies,
                params=cur_params,
                json=cur_json,
                data=cur_data,
                timeout=timeout,
                allow_redirects=False if manual_redirects else allow_redirects,
                proxy=effective_proxy,
                impersonate=target,
                default_headers=False,
                verify=self._verify,
                stream=True,
                discard_cookies=True,
            )
            recorded = _recorded_headers(cur_headers, cur_cookies)
            if fresh:
                merged_opts = {
                    **self._base_opts(effective_proxy),
                    CurlOpt.FRESH_CONNECT: 1,
                }
                if overrides:
                    merged_opts[CurlOpt.RESOLVE] = overrides
                tmp = _make_async_session(
                    max_clients=2,
                    default_headers=False,
                    verify=self._verify,
                    proxy=effective_proxy,
                    trust_env=False,
                    discard_cookies=True,
                    curl_options=merged_opts,
                )
                try:
                    raw = await tmp.request(cur_method, cur_url, **req_kwargs)
                except CurlError as err:
                    _attach_request_meta(err, cur_url, recorded)
                    await tmp.close()
                    raise
                except BaseException:
                    await tmp.close()
                    raise
                if not (
                    manual_redirects
                    and raw.status_code in REDIRECT_STATUSES
                    and raw.headers.get("location")
                ):
                    return _CurlAsyncResponse(raw, recorded, owner=tmp)
                location = raw.headers.get("location")
                status_code = raw.status_code
                await raw.aclose()
                await tmp.close()
            else:
                active = (
                    self._get_override_session(overrides, effective_proxy)
                    if (overrides or effective_proxy != self._proxy)
                    else session
                )
                try:
                    raw = await active.request(cur_method, cur_url, **req_kwargs)
                except CurlError as err:
                    _attach_request_meta(err, cur_url, recorded)
                    raise
                if not (
                    manual_redirects
                    and raw.status_code in REDIRECT_STATUSES
                    and raw.headers.get("location")
                ):
                    return _CurlAsyncResponse(raw, recorded)
                location = raw.headers.get("location")
                status_code = raw.status_code
                await raw.aclose()

            hops += 1
            if hops > MAX_REDIRECTS:
                err = CurlHTTPError(f"Exceeded {MAX_REDIRECTS} redirects")
                _attach_request_meta(err, cur_url, recorded)
                raise err
            try:
                cur_url = _validate_redirect_url(cur_url, location)
            except CurlError as err:
                _attach_request_meta(err, cur_url, recorded)
                raise
            cur_params = None
            if status_code == 303 or (
                status_code in (301, 302) and cur_method == "POST"
            ):
                cur_method = "GET"
                cur_json = None
                cur_data = None
                cur_headers = _strip_headers(
                    cur_headers, ("content-length", "content-type")
                )
            drop = to_drop(cur_url) if to_drop else ()
            if drop:
                cur_headers = _strip_headers(cur_headers, drop)
                cur_cookies = None


class CurlSyncClient:
    """Wrapper around ``curl_cffi.requests.Session`` for ``sessionManager`` sync calls."""

    def __init__(
        self,
        *,
        proxy: str | None,
        ssl_verify_off: bool,
        read_timeout: float | None = None,
    ):
        _require_curl_cffi()
        self._proxy = proxy
        self._verify = _verify_arg(ssl_verify_off)
        self._read_timeout = read_timeout
        self._session: Any = None
        self._proxy_sessions: dict[str | None, Any] = {}

    def _ensure(self) -> Any:
        if self._session is None:
            session_cls: Any = Session
            self._session = session_cls(
                default_headers=False,
                verify=self._verify,
                proxy=self._proxy,
                trust_env=False,
                discard_cookies=True,
                curl_options=_base_curl_opts(self._proxy, self._read_timeout),
            )
        return self._session

    def _get_proxy_session(self, effective_proxy: str | None) -> Any:
        cached = self._proxy_sessions.get(effective_proxy)
        if cached is None:
            session_cls: Any = Session
            cached = session_cls(
                default_headers=False,
                verify=self._verify,
                proxy=effective_proxy,
                trust_env=False,
                discard_cookies=True,
                curl_options=_base_curl_opts(effective_proxy, self._read_timeout),
            )
            self._proxy_sessions[effective_proxy] = cached
        return cached

    def __enter__(self):
        self._ensure()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        sessions = []
        if self._session is not None:
            sessions.append(self._session)
            self._session = None
        if self._proxy_sessions:
            sessions.extend(self._proxy_sessions.values())
            self._proxy_sessions.clear()
        first_error = None
        for session in sessions:
            try:
                session.close()
            except Exception as exc:  # noqa: BLE001
                if first_error is None:
                    first_error = exc
        _raise_close_error(first_error, exc_type)

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict | None = None,
        cookies: dict | None = None,
        params=None,
        json=None,
        data=None,
        proxy: str | None = None,
        allow_redirects: bool = True,
        login_headers=(),
        guard_redirects: bool = False,
        connect_timeout=None,
        read_timeout=None,
        total_timeout=None,
    ) -> _CurlSyncResponse:
        session = self._ensure()
        ua = (headers or {}).get("user-agent") or (headers or {}).get("User-Agent")
        target = impersonate_target(ua)
        timeout = _build_timeout(connect_timeout, read_timeout, total_timeout)
        drop_list = _redirect_drop_list(login_headers, headers, cookies)
        manual_redirects = bool(allow_redirects and guard_redirects and drop_list)
        to_drop = (
            host_allowlist._login_to_drop(url, drop_list)
            if manual_redirects
            else None
        )

        cur_url = str(url)
        cur_method = method.upper()
        cur_headers = dict(headers or {})
        cur_cookies = dict(cookies) if cookies else None
        cur_params = params
        cur_json = json
        cur_data = data
        hops = 0

        while True:
            effective_proxy = proxy if proxy is not None else self._proxy
            active = (
                self._get_proxy_session(effective_proxy)
                if effective_proxy != self._proxy
                else session
            )
            recorded = _recorded_headers(cur_headers, cur_cookies)
            try:
                raw = active.request(
                    cur_method,
                    cur_url,
                    headers=cur_headers,
                    cookies=cur_cookies,
                    params=cur_params,
                    json=cur_json,
                    data=cur_data,
                    timeout=timeout,
                    allow_redirects=False if manual_redirects else allow_redirects,
                    proxy=effective_proxy,
                    impersonate=target,
                    default_headers=False,
                    verify=self._verify,
                    discard_cookies=True,
                )
            except CurlError as err:
                _attach_request_meta(err, cur_url, recorded)
                raise
            if not (
                manual_redirects
                and raw.status_code in REDIRECT_STATUSES
                and raw.headers.get("location")
            ):
                return _CurlSyncResponse(raw, recorded)
            location = raw.headers.get("location")
            status_code = raw.status_code
            raw.close()
            hops += 1
            if hops > MAX_REDIRECTS:
                err = CurlHTTPError(f"Exceeded {MAX_REDIRECTS} redirects")
                _attach_request_meta(err, cur_url, recorded)
                raise err
            try:
                cur_url = _validate_redirect_url(cur_url, location)
            except CurlError as err:
                _attach_request_meta(err, cur_url, recorded)
                raise
            cur_params = None
            if status_code == 303 or (
                status_code in (301, 302) and cur_method == "POST"
            ):
                cur_method = "GET"
                cur_json = None
                cur_data = None
                cur_headers = _strip_headers(
                    cur_headers, ("content-length", "content-type")
                )
            drop = to_drop(cur_url) if to_drop else ()
            if drop:
                cur_headers = _strip_headers(cur_headers, drop)
                cur_cookies = None


async def close_response(r) -> None:
    """Close either an aiohttp response or a curl_cffi async response cleanly."""
    if r is None:
        return
    aclose = getattr(r, "aclose", None)
    if aclose is not None:
        await aclose()
    else:
        r.close()


async def release_response(r) -> None:
    """Release either an aiohttp response or a curl_cffi async response cleanly."""
    if r is None:
        return
    aclose = getattr(r, "aclose", None)
    if aclose is not None:
        await aclose()
    else:
        r.release()
