"""OnlyFans answers 403 for a stream that's over or isn't paid for.

That's about the stream, not the login: it mustn't warn about the login or slow
the other requests down. Runs the real session against a local server.
"""

import asyncio
import logging
from types import SimpleNamespace

import pytest
from aiohttp import ClientResponseError, web

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.sites.onlyfans.live as live
import ofscraper.sites.onlyfans.live_agora as live_agora
import ofscraper.utils.settings as settings
from ofscraper.managers.sessionmanager.sessionmanager import (
    AUTH,
    FORBIDDEN,
    TOO_MANY,
    sessionManager,
)

OVER = '{"error":{"code":0,"message":"Stream is unavailable."}}'
UNPAID = '{"error":{"code":0,"message":"Please ensure you have paid."}}'
REFUSED = "<html><body>Access denied</body></html>"


class Session(sessionManager):
    """The OnlyFans session without its login."""

    def requests_async(self, *args, **kwargs):
        return super().requests_async(
            *args, exceptions=[TOO_MANY, AUTH, FORBIDDEN], **kwargs
        )


@pytest.fixture
def ask(monkeypatch):
    """Run one of the livestream requests; gives its result (or error), how often
    the server was asked, the login warnings and the session's wait."""
    monkeypatch.setattr(
        settings, "get_settings", lambda *a, **k: SimpleNamespace(ssl_verify="false")
    )

    def run(call, text, status=403):
        async def main():
            asked, warned = [], []

            async def answer(request):
                asked.append(request.path)
                return web.Response(status=status, text=text)

            app = web.Application()
            app.router.add_get("/{tail:.*}", answer)
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/stream"
            monkeypatch.setattr(live, "_stream_active_url", lambda username: url)
            monkeypatch.setattr(live_agora, "join_url", lambda user_id: url)
            try:
                async with Session(
                    retries=2, wait_min=0, wait_max=0, log=logging.getLogger("shared")
                ) as c:
                    monkeypatch.setattr(c, "print_auth_warning", warned.append)
                    c._forbidden_sleeper.reset_sleep()
                    # a slowed down session would really wait here
                    monkeypatch.setattr(
                        c._forbidden_sleeper, "async_do_sleep", _no_wait
                    )
                    before = c._forbidden_sleeper.sleep
                    try:
                        got = await call(c)
                    except Exception as e:
                        got = e
                    slowed = c._forbidden_sleeper.sleep != before
                    c._forbidden_sleeper.reset_sleep()
                    return got, len(asked), len(warned), slowed
            finally:
                await runner.cleanup()

        return asyncio.run(main())

    return run


async def _no_wait(*args, **kwargs):
    return False


def test_a_stream_thats_over_has_nothing_to_join(ask):
    got = ask(lambda c: live_agora.fetch_credentials(c, 1), OVER)
    assert got == (None, 1, 0, False)


def test_a_stream_thats_over_isnt_live(ask):
    assert ask(lambda c: live.still_live(c, "creator_a"), OVER) == (False, 1, 0, False)
    assert ask(lambda c: live.active_stream(c, "creator_a"), OVER) == ({}, 1, 0, False)


def test_a_stream_that_isnt_paid_for_is_refused_once(ask):
    error, *rest = ask(lambda c: live_agora.fetch_credentials(c, 1), UNPAID)
    assert isinstance(error, ClientResponseError) and error.status == 403
    assert rest == [1, 0, False]


def test_any_other_403_still_warns_and_slows_down(ask):
    error, *rest = ask(lambda c: live_agora.fetch_credentials(c, 1), REFUSED)
    assert isinstance(error, ClientResponseError) and error.status == 403
    assert rest == [2, 2, True]
    # and it doesn't say whether the creator is live
    assert ask(lambda c: live.still_live(c, "creator_a"), REFUSED)[0] is None
