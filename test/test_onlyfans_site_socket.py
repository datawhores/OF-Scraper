"""OnlyFans' own socket, and the stream starts it reports. The socket is a real one, on this computer."""

import asyncio
import contextlib
import json
from types import SimpleNamespace

import pytest
from aiohttp import web

import ofscraper.main.open.load  # noqa: F401
import ofscraper.managers.manager as manager
import ofscraper.utils.auth.file as auth_file
import ofscraper.utils.paths.common as common_paths
import ofscraper.utils.settings as settings
import ofscraper.utils.system.ffmpeg as ffmpeg_finder
from ofscraper.sites.onlyfans import live, live_agora, live_start, site_socket
from ofscraper.utils.live import runtime as shared

START = json.dumps({"hidden_stream_start": {"stream_id": 9, "user_id": 1}})


class Response:
    def __init__(self, data):
        self.status = 200
        self.data = data

    async def json_(self):
        return self.data


class Client:
    port = 0

    @contextlib.asynccontextmanager
    async def requests_async(self, url=None, **_):
        if url.endswith("/ws-auth"):
            yield Response({"wsUrl": f"http://127.0.0.1:{self.port}/ws2/", "wsAuthToken": "token"})
        else:
            yield Response({"isActive": True})


@contextlib.asynccontextmanager
async def server(client, *scripts):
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
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    client.port = runner.addresses[0][1]
    try:
        yield logins
    finally:
        await runner.cleanup()


@contextlib.asynccontextmanager
async def listening(client, handlers):
    task = asyncio.create_task(site_socket.listen(client, handlers, "UA/1"))
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def until(condition):
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.01)


def test_each_event_reaches_its_handler_whatever_else_arrives():
    async def go():
        client, got = Client(), []

        def handler(value):
            got.append(value)
            if value == 1:
                raise ValueError("bad event")

        texts = ["not json", "[]", '{"other": 3}', '{"mine": 1}', '{"mine": 2, "other": 4}']
        async with server(client, texts) as logins, listening(client, {"mine": [handler]}):
            await until(lambda: len(got) == 2)
        assert got == [1, 2]
        assert logins == [{"act": "connect", "token": "token"}]

    asyncio.run(go())


def test_it_connects_again_after_the_socket_closes(monkeypatch):
    monkeypatch.setattr(site_socket, "WAIT_MIN", 0)

    async def go():
        client, got = Client(), []
        async with server(client, [], ['{"mine": 1}']) as logins, listening(client, {"mine": [got.append]}):
            await until(lambda: got)
        assert len(logins) == 2

    asyncio.run(go())


def test_a_silent_connection_is_replaced(monkeypatch):
    monkeypatch.setattr(site_socket, "WAIT_MIN", 0)
    monkeypatch.setattr(site_socket, "QUIET_MAX", 0.05)

    async def go():
        client = Client()
        async with server(client, []) as logins, listening(client, {}):
            await until(lambda: len(logins) > 1)

    asyncio.run(go())


def test_the_ping_is_the_sites_own(monkeypatch):
    monkeypatch.setattr(site_socket, "PING_EVERY", 0)
    sent = []

    class Socket:
        async def send_str(self, text):
            sent.append(json.loads(text))
            if len(sent) == 2:
                raise ConnectionError

    with pytest.raises(ConnectionError):
        asyncio.run(site_socket._ping(Socket()))
    assert sent == [{"act": "get_onlines", "ids": []}] * 2


# ------------------------------------------------------------ stream starts

def fake_watcher(**values):
    polls = []
    base = {"active": {}, "suppressed": set(), "paused": False, "max_concurrent": 2}
    return SimpleNamespace(**{**base, **values}, polls=polls, request_poll=lambda: polls.append(1))


def follow(monkeypatch, watcher, answers, events=({"user_id": 1},), targets=({"accountId": 1},)):
    """How many times OnlyFans was asked, after every wait has passed."""
    monkeypatch.setattr(live_start, "WAITS", (0,) * 5)
    asked, answers = [], iter(answers)

    async def is_live(uid):
        asked.append(uid)
        return next(answers, True)

    async def go():
        starts = live_start.StreamStarts(watcher, is_live)
        starts.on_poll(state="targets", site="onlyfans", targets=targets)
        for event in events:
            starts.on_start(event)
        await asyncio.gather(*starts.tasks.values())

    asyncio.run(go())
    return asked


def test_a_stream_that_isnt_ready_is_asked_about_until_it_is(monkeypatch):
    watcher = fake_watcher()
    watcher.request_poll = lambda: (watcher.polls.append(1), watcher.active.update({"1": None}))
    assert follow(monkeypatch, watcher, [False, None, True]) == ["1"] * 3
    assert len(watcher.polls) == 1


def test_a_join_that_failed_is_tried_again_soon(monkeypatch):
    watcher = fake_watcher()  # never gets to recording
    follow(monkeypatch, watcher, [])
    assert len(watcher.polls) == 6


def test_the_same_event_twice_is_followed_once(monkeypatch):
    assert len(follow(monkeypatch, fake_watcher(), [], events=({"user_id": 1}, {"user_id": 1}))) == 6


@pytest.mark.parametrize("state", [
    {"suppressed": {"1"}}, {"paused": True}, {"active": {"1": None}}, {"active": {"2": None}, "max_concurrent": 1},
])
def test_nothing_is_asked_when_no_recording_could_start(monkeypatch, state):
    assert follow(monkeypatch, fake_watcher(**state), []) == []


def test_creators_who_arent_watched_are_ignored(monkeypatch):
    assert follow(monkeypatch, fake_watcher(), [], targets=({"accountId": 2},)) == []


def test_a_stream_start_is_recorded_long_before_the_next_check(monkeypatch, tmp_path):
    client, joined, stop = Client(), [], asyncio.Event()
    checks = []
    stub = SimpleNamespace(**{
        **dict(settings.get_settings()), "site": "onlyfans", "usernames": None, "excluded_username": None,
        "live": False, "live_watch": True, "live_interval": 3600, "live_max": None, "live_chat": False,
        "mark_read": [], "download_new": [],
    })
    monkeypatch.setattr(settings, "get_settings", lambda: stub)
    monkeypatch.setattr(settings, "get_args", lambda copy=False: stub)
    monkeypatch.setattr(auth_file, "read_auth", lambda: {"user_agent": "UA/1"})
    monkeypatch.setattr(common_paths, "get_save_location", lambda *a, **k: str(tmp_path))
    monkeypatch.setattr(ffmpeg_finder, "get_ffmpeg", lambda: "ffmpeg")

    @contextlib.asynccontextmanager
    async def session(*args, **kwargs):
        yield client

    monkeypatch.setattr(manager, "Manager", SimpleNamespace(session=SimpleNamespace(aget_ofsession=session)))

    async def online(c, checks_=None, **_):
        checks.append(1)
        creator = {"accountId": 1, "username": "creator_a"}
        shared.emit_targets("onlyfans", [creator])
        return [creator] if len(checks) > 1 else []

    async def capture(c, *, username, **kwargs):
        joined.append(username)
        stop.set()
        return []

    monkeypatch.setattr(live, "get_online_streams", online)
    monkeypatch.setattr(live_agora, "capture", capture)

    async def go():
        async with server(client, [START]):
            await asyncio.wait_for(live.run(True, stop), timeout=10)

    asyncio.run(go())
    assert joined == ["creator_a"]
