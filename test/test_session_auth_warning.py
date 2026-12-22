"""A refused request in a session older than AUTH_WARNING_TIMEOUT: the caller
gets the refusal itself, and the warning shows none of the login."""

import asyncio
import logging
from types import SimpleNamespace

import aiohttp
import arrow
import httpx
import pytest

import ofscraper.managers.sessionmanager.sessionmanager as sm

LOGIN = "a-private-login-value"


@pytest.fixture
def old_session(monkeypatch):
    log = logging.getLogger("test_session_auth_warning")
    session = sm.sessionManager(log=log)
    session._last_auth_warn_date = arrow.now().shift(hours=-1)
    slept = []

    async def async_sleep(*_):
        slept.append("async")

    sleeper = SimpleNamespace(
        toomany_req=lambda *_: slept.append("sync"), async_toomany_req=async_sleep
    )
    monkeypatch.setattr(session, "_forbidden_sleeper", sleeper)
    monkeypatch.setattr(sm.time, "sleep", lambda *_: slept.append("sync"))
    monkeypatch.setattr(sm.asyncio, "sleep", async_sleep)
    monkeypatch.setattr(
        "ofscraper.utils.auth.request.auth_file.read_auth", lambda: {"sess": LOGIN}
    )
    return session, slept


@pytest.mark.parametrize("status", [400, 401, 403])
@pytest.mark.parametrize("is_async", [True, False])
def test_a_refusal_warns_and_waits(old_session, caplog, capsys, status, is_async):
    session, slept = old_session
    kinds = [sm.FORBIDDEN, sm.AUTH]
    with caplog.at_level(logging.WARNING, logger="test_session_auth_warning"):
        # the second one is within AUTH_WARNING_TIMEOUT of the first
        for _ in range(2):
            if is_async:
                error = aiohttp.ClientResponseError(None, (), status=status)
                asyncio.run(session._async_handle_error(error, kinds))
            else:
                request = httpx.Request("GET", "https://onlyfans.com/api2/v2/init")
                error = httpx.HTTPStatusError(
                    "", request=request, response=httpx.Response(status, request=request)
                )
                session._handle_error(error, kinds)
    assert slept == ["async" if is_async else "sync"] * 2
    assert [str(status) in r.getMessage() for r in caplog.records] == [True]
    out = capsys.readouterr()
    assert LOGIN not in out.out + out.err + caplog.text
