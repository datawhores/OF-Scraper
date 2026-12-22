"""OnlyFans' New Stream push: signing up, reading a push, and checking at once.

The push service is a small server on localhost that answers as Mozilla's does;
OnlyFans is a stand-in session. No request leaves the machine.
"""

import asyncio
import contextlib
import json
import os

import http_ece
import pytest
from aiohttp import web
from cryptography.hazmat.primitives.asymmetric import ec

from ofscraper.sites.onlyfans import live, live_push
from ofscraper.utils.live import runtime as shared

SITE_KEY = "BSiteKey"
SETTINGS = [{"code": "subscriptions", "items": [{"code": "new_stream", "isEnabled": True}]}]


def encrypted(subscription: dict, text: str, encoding="aes128gcm") -> dict:
    """``text`` as the push service hands it on, encrypted as a site does."""
    keys = subscription["keys"]
    sender = ec.generate_private_key(ec.SECP256R1())
    salt = os.urandom(16)
    data = http_ece.encrypt(
        text.encode(), salt=salt, private_key=sender, dh=live_push._unb64(keys["p256dh"]),
        auth_secret=live_push._unb64(keys["auth"]), version=encoding,
    )
    headers = {"encoding": encoding}
    if encoding == "aesgcm":
        from cryptography.hazmat.primitives import serialization as s

        point = sender.public_key().public_bytes(s.Encoding.X962, s.PublicFormat.UncompressedPoint)
        headers["encryption"] = f"salt={live_push._b64(salt)}"
        headers["crypto_key"] = f"dh={live_push._b64(point)};p256ecdsa=abc"
    return {"messageType": "notification", "channelID": "ch", "version": "v1",
            "data": live_push._b64(data), "headers": headers}


class Reply:
    def __init__(self, body, status=200):
        self.body, self.status = body, status

    async def json_(self):
        return self.body


class OnlyFans:
    """The three requests the sign-up makes."""

    def __init__(self, settings=SETTINGS, refuse=False):
        self.settings, self.refuse, self.told = settings, refuse, []

    @contextlib.asynccontextmanager
    async def requests_async(self, url, method="get", json=None, **_):
        if url.endswith("/init"):
            yield Reply({"pwaPublicKey": SITE_KEY + "="})
        elif url.endswith("/push-token/pwa"):
            assert method == "put"
            self.told.append(json["subscription"])
            yield Reply({}, 403 if self.refuse else 200)
        else:
            yield Reply(self.settings)


class PushService:
    """Answers hello and register; ``send`` goes to the last connection."""

    def __init__(self):
        self.said, self.sockets, self.connected = [], [], asyncio.Event()

    async def handle(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.append(ws)
        async for frame in ws:
            message = json.loads(frame.data)
            self.said.append(message)
            if message["messageType"] == "hello":
                await ws.send_json({"messageType": "hello", "status": 200, "uaid": message.get("uaid") or "me"})
            elif message["messageType"] == "register":
                await ws.send_json({"messageType": "register", "status": 200, "channelID": message["channelID"],
                                    "pushEndpoint": f"https://push.example/{len(self.said)}"})
        return ws

    def kinds(self):
        return [m["messageType"] for m in self.said]


@contextlib.asynccontextmanager
async def listening(monkeypatch, path, site, got):
    service = PushService()
    app = web.Application()
    app.router.add_get("/", service.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    tcp = web.TCPSite(runner, "127.0.0.1", 0)
    await tcp.start()
    port = tcp._server.sockets[0].getsockname()[1]
    monkeypatch.setattr(live_push, "PUSH_SERVICE", f"ws://127.0.0.1:{port}/")
    monkeypatch.setattr(live_push, "RETRY_WAIT", 0.01)
    task = asyncio.create_task(live_push.listen(site, path, got.append))
    try:
        yield service
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await runner.cleanup()


async def until(condition):
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("encoding", ["aes128gcm", "aesgcm"])
def test_a_push_from_onlyfans_is_read_and_acknowledged(monkeypatch, tmp_path, encoding):
    async def main():
        site, got = OnlyFans(), []
        async with listening(monkeypatch, tmp_path / "push.json", site, got) as service:
            await until(lambda: site.told)
            assert service.said[1]["key"] == SITE_KEY
            assert site.told[0]["endpoint"].startswith("https://push.example/")
            await service.sockets[-1].send_json(encrypted(site.told[0], '{"title": "live"}', encoding))
            await until(lambda: got and "ack" in service.kinds())
        assert got == [{"title": "live"}]

    asyncio.run(main())


def test_the_address_is_kept_over_a_restart_and_a_lost_connection(monkeypatch, tmp_path):
    async def main():
        path = tmp_path / "push.json"
        first = OnlyFans()
        async with listening(monkeypatch, path, first, []) as service:
            await until(lambda: first.told)
            await service.sockets[-1].close()
            await until(lambda: service.kinds() == ["hello", "register", "hello"])
        again, got = OnlyFans(), []
        async with listening(monkeypatch, path, again, got) as service:
            await until(lambda: again.told)
            assert service.said == [{"messageType": "hello", "use_webpush": True, "uaid": "me"}]
            # a push held while the app was closed can still be read
            await service.sockets[-1].send_json(encrypted(first.told[0], "{}"))
            await until(lambda: got)
        assert again.told == first.told[:1] and len(first.told) == 1

    asyncio.run(main())


def test_a_push_that_cant_be_read_still_counts(monkeypatch, tmp_path):
    async def main():
        site, got = OnlyFans(), []
        async with listening(monkeypatch, tmp_path / "push.json", site, got) as service:
            await until(lambda: site.told)
            await service.sockets[-1].send_json(
                {"messageType": "notification", "channelID": "ch", "version": "v", "data": "AAAA", "headers": {}}
            )
            await until(lambda: got)
        assert got == [{}]

    asyncio.run(main())


def test_it_says_when_onlyfans_wont_send_any(monkeypatch, tmp_path, caplog):
    off = [{"code": "subscriptions", "items": [{"code": "new_stream", "isEnabled": False}]}]

    async def main():
        site = OnlyFans(settings=off)
        async with listening(monkeypatch, tmp_path / "a.json", site, []):
            await until(lambda: "New Stream push notification is off" in caplog.text)
        site = OnlyFans(refuse=True)
        async with listening(monkeypatch, tmp_path / "b.json", site, []):
            await until(lambda: len(site.told) > 2)
        refused = [r for r in caplog.records if "refused the push address (HTTP 403)" in r.message]
        assert [r.levelname for r in refused if r.levelname != "DEBUG"] == ["WARNING"]

    asyncio.run(main())


def test_a_damaged_file_starts_a_new_subscription(tmp_path):
    path = tmp_path / "push.json"
    path.write_text("[]", encoding="utf-8")
    assert "endpoint" not in live_push.Subscription(path).saved


def test_a_push_makes_the_watcher_check_at_once():
    async def main():
        checks, stop = [], asyncio.Event()

        async def fetch_online():
            checks.append(1)
            if len(checks) == 2:
                stop.set()
            return []

        watcher = shared.LiveWatcher(fetch_online, None, interval=3600, jitter=0, site="onlyfans")
        run = asyncio.create_task(watcher.run(stop))
        await until(lambda: checks)
        live.pushed(watcher)({"title": "live"})
        async with asyncio.timeout(10):
            await run
        assert len(checks) == 2

    asyncio.run(main())


class Chats:
    """OnlyFans' chats: ``muted`` holds the account ids whose notifications are muted."""

    def __init__(self, muted, chats=(), missing=(), page=2):
        self.muted, self.chats, self.missing, self.page, self.asked = set(muted), list(chats), set(missing), page, []

    @contextlib.asynccontextmanager
    async def requests_async(self, url, method="get", **_):
        self.asked.append(url)
        path, _, query = url.partition("?")
        if path.endswith("/chats"):
            offset = int(dict(p.split("=") for p in query.split("&"))["offset"])
            rows = self.chats[offset:offset + self.page]
            yield Reply({"list": [{"withUser": {"id": i}, "isMutedNotifications": i in self.muted} for i in rows],
                         "hasMore": offset + self.page < len(self.chats)})
        else:
            who = int(path.rsplit("/", 1)[1])
            yield Reply({}, 404) if who in self.missing else Reply({"isMutedNotifications": who in self.muted})


def test_each_named_creator_is_asked_about_on_their_own():
    of = Chats(muted={2})
    assert asyncio.run(live_push.muted(of, {1: "one", 2: "two", 3: "three"}, everyone=False)) == ["two"]
    assert len(of.asked) == 3 and not any("/chats?" in u for u in of.asked)


def test_a_creator_never_messaged_isnt_muted():
    assert asyncio.run(live_push.muted(Chats(muted=(), missing={1}), {1: "one"}, everyone=False)) == []


def test_everyone_is_read_from_the_chat_list():
    of = Chats(muted={2, 9}, chats=[1, 2, 3, 9, 5])
    # 9 is muted but not watched: an expired subscription
    assert asyncio.run(live_push.muted(of, {1: "one", 2: "two", 3: "three"}, everyone=True)) == ["two"]
    assert len(of.asked) == 3 and all("/chats?" in u for u in of.asked)


def test_a_muted_creator_is_named_once(caplog):
    caplog.set_level("INFO")
    told = live_push.MuteNotes()
    told.note(["two"])
    told.note(["two"])
    said = [r.getMessage() for r in caplog.records if "muted" in r.getMessage()]
    assert len(said) == 1 and "two" in said[0]


def test_the_push_service_is_reached_through_the_proxy(monkeypatch, tmp_path):
    async def main():
        asked = []

        async def proxy(request):
            asked.append(request.raw_path)
            return web.Response(status=502)

        runner = web.ServerRunner(web.Server(proxy))
        await runner.setup()
        tcp = web.TCPSite(runner, "127.0.0.1", 0)
        await tcp.start()
        port = tcp._server.sockets[0].getsockname()[1]
        real = live_push.of_env.getattr
        monkeypatch.setattr(live_push.of_env, "getattr",
                            lambda key, *a: f"http://127.0.0.1:{port}" if key == "PROXY" else real(key, *a))
        try:
            async with listening(monkeypatch, tmp_path / "push.json", OnlyFans(), []) as service:
                await until(lambda: asked or service.said)
                assert asked and not service.said
        finally:
            await runner.cleanup()

    asyncio.run(main())


@pytest.mark.parametrize("steady, waits", [(60, [5, 10, 20]), (0, [5, 5, 5])])
def test_a_connection_that_keeps_dropping_is_tried_less_often(monkeypatch, tmp_path, steady, waits):
    async def main():
        async def dropped(ws, sub, on_push):
            pass

        slept, real_sleep = [], asyncio.sleep

        async def sleep(seconds):
            if seconds >= 5:
                slept.append(seconds)
            await real_sleep(0)

        async with listening(monkeypatch, tmp_path / "push.json", OnlyFans(), []):
            monkeypatch.setattr(live_push, "RETRY_WAIT", 5)
            monkeypatch.setattr(live_push, "STEADY", steady, raising=False)
            monkeypatch.setattr(live_push, "_receive", dropped)
            monkeypatch.setattr(live_push.asyncio, "sleep", sleep)
            await until(lambda: len(slept) >= 3)
        assert slept[:3] == waits

    asyncio.run(main())


def test_one_creator_that_cant_be_asked_about_doesnt_hide_the_others():
    of = Chats(muted={1, 3})
    real = of.requests_async

    def fails_for_two(url, **options):
        if url.endswith("/2"):
            raise ConnectionError("reset")
        return real(url, **options)

    of.requests_async = fails_for_two
    names = {1: "one", 2: "two", 3: "three"}
    assert asyncio.run(live_push.muted(of, names, everyone=False)) == ["one", "three"]


def test_the_mute_check_follows_a_change_of_who_is_watched(monkeypatch):
    """The live screen can turn the followed creators on or off while it runs."""
    everyone, asked = [False, True], []

    async def muted(c, targets, all_of_them):
        asked.append(all_of_them)
        if len(asked) == 2:
            raise asyncio.CancelledError
        return []

    monkeypatch.setattr(live_push, "muted", muted)
    monkeypatch.setattr(live_push, "MUTED_EVERY", 0)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(live_push.watch_muted(None, lambda: {1: "one"}, lambda: everyone.pop(0)))
    assert asked == [False, True]
