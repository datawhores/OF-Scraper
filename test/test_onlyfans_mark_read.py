"""--mark-read: chosen creators' chats are marked as read. The socket is a real one, on this computer."""

import asyncio
import contextlib
import json

import cloup
import pytest
from aiohttp import web
from click.testing import CliRunner

import ofscraper.main.open.load  # noqa: F401
from ofscraper.sites.onlyfans import mark_read
from ofscraper.utils.args.parse.arguments import automatic
from ofscraper.utils.args.parse.group_bundles.main import check_mark_read

NOISY, OTHER = 101, 202
MARK = "/mark-as-read"


class Response:
    def __init__(self, status, data=None):
        self.status = status
        self.data = data

    async def json_(self):
        return self.data


class OnlyFans:
    """Answers the few requests made, and keeps the unread counts."""

    def __init__(self, port=0, unread=None):
        self.port = port
        self.unread = unread or {}
        self.marked = []
        self.fail_marks = 0

    @contextlib.asynccontextmanager
    async def requests_async(self, url=None, method="get", **_):
        yield self.answer(url, method)

    def answer(self, url, method):
        if url.endswith("/users/ws-auth"):
            return Response(200, {"wsUrl": f"http://127.0.0.1:{self.port}/ws2/", "wsAuthToken": "token"})
        if url.endswith(MARK):
            assert method == "post"
            if self.fail_marks:
                self.fail_marks -= 1
                raise ConnectionError("no answer")
            uid = int(url.removesuffix(MARK).rsplit("/", 1)[1])
            self.marked.append(uid)
            self.unread[uid] = 0
            return Response(200, {"success": True})
        if "/chats/" in url:
            return Response(200, {"unreadMessagesCount": self.unread.get(int(url.rsplit("/", 1)[1]), 0)})
        uid = {"noisy": NOISY, "other": OTHER}.get(url.rsplit("/", 1)[1])
        return Response(200, {"id": uid}) if uid else Response(404)


def message(uid):
    return json.dumps({"api2_chat_message": {"id": 1, "fromUser": {"id": uid}, "price": 5, "isTip": True}})


@contextlib.asynccontextmanager
async def socket_server(site, scripts):
    """Each connection logs in, is sent the next script's messages, then closes (or stays, for the last)."""
    logins = []

    async def handler(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        logins.append(json.loads((await ws.receive()).data))
        await ws.send_str(json.dumps({"connected": True, "v": "1"}))
        for text in scripts[min(len(logins), len(scripts)) - 1]:
            await ws.send_str(text)
        if len(logins) >= len(scripts):
            async for _ in ws:
                pass
        return ws

    app = web.Application()
    app.router.add_get("/ws2/", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    server = web.TCPSite(runner, "127.0.0.1", 0)
    await server.start()
    site.port = runner.addresses[0][1]
    try:
        yield logins
    finally:
        await runner.cleanup()


async def until(condition):
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.01)


@contextlib.asynccontextmanager
async def running(site, names):
    task = asyncio.create_task(mark_read.run(site, names, "UA/1"))
    try:
        yield task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_a_message_from_a_named_creator_is_marked_and_nobody_elses():
    async def go():
        site = OnlyFans()
        texts = ["not json", "[]", '{"chat_messages": 3}', message(OTHER), message(NOISY)]
        async with socket_server(site, [texts]) as logins, running(site, ["@Noisy"]):
            await until(lambda: site.marked)
        assert site.marked == [NOISY]
        assert logins == [{"act": "connect", "token": "token"}]

    asyncio.run(go())


def test_what_was_unread_at_the_start_is_marked():
    async def go():
        site = OnlyFans(unread={NOISY: 4, OTHER: 2})
        async with socket_server(site, [[]]), running(site, ["noisy"]):
            await until(lambda: site.marked)
        assert site.unread == {NOISY: 0, OTHER: 2}

    asyncio.run(go())


def test_it_connects_again_after_the_socket_closes(monkeypatch):
    monkeypatch.setattr(mark_read, "WAIT_MIN", 0)

    async def go():
        site = OnlyFans()
        async with socket_server(site, [[], [message(NOISY)]]) as logins, running(site, ["noisy"]):
            await until(lambda: site.marked)
        assert len(logins) == 2

    asyncio.run(go())


def test_a_silent_connection_is_replaced(monkeypatch):
    monkeypatch.setattr(mark_read, "WAIT_MIN", 0)
    monkeypatch.setattr(mark_read, "QUIET_MAX", 0.05)

    async def go():
        site = OnlyFans()
        async with socket_server(site, [[]]) as logins, running(site, ["noisy"]):
            await until(lambda: len(logins) > 1)

    asyncio.run(go())


def test_a_failed_mark_doesnt_stop_the_next():
    async def go():
        site = OnlyFans()
        site.fail_marks = 1
        async with socket_server(site, [[message(NOISY), message(NOISY)]]), running(site, ["noisy"]):
            await until(lambda: site.marked)

    asyncio.run(go())


def test_a_creator_that_isnt_found_is_named(caplog):
    asyncio.run(mark_read.run(OnlyFans(), ["gone"]))
    assert "gone wasn't found" in caplog.text


def test_the_option_takes_several_names_and_needs_live_watch():
    got = {}

    @cloup.command()
    @automatic.mark_read_option
    def command(mark_read):
        got["names"] = mark_read

    assert CliRunner().invoke(command, ["--mark-read", "a,@b", "--mark-read", "a c"]).exit_code == 0
    assert sorted(mark_read.clean_names(got["names"])) == ["a", "b", "c"]
    with pytest.raises(cloup.UsageError, match="--live-watch"):
        check_mark_read({"mark_read": ["a"]})
    check_mark_read({"mark_read": ["a"], "live_watch": True})
    check_mark_read({})
