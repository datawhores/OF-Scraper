"""Fansly's main socket: a stream event makes --live-watch check at once.

The socket is a fake with the same send/recv/close shape as ``live_chat``'s connector; nothing leaves the
machine.
"""

import asyncio
import json

import pytest

from ofscraper.sites.fansly import live_chat, live_socket

TOKEN = "tok"


def service(service_id, event):
    return json.dumps({"t": 10000, "d": json.dumps({"serviceId": service_id, "event": json.dumps(event)})})


class Socket:
    def __init__(self, frames):
        self.frames, self.sent, self.closed = list(frames), [], False

    async def send(self, frame):
        self.sent.append(frame)

    async def recv(self):
        if self.frames:
            return self.frames.pop(0)
        await asyncio.sleep(3600)

    async def close(self):
        self.closed = True


def run(frames_per_connection, wanted=1, timeout=2):
    sockets = [Socket(f) for f in frames_per_connection]
    made = iter(sockets)
    checks = []
    done = asyncio.Event()

    async def connect():
        return next(made)

    def check():
        checks.append(1)
        if len(checks) >= wanted:
            done.set()

    async def go():
        task = asyncio.create_task(live_socket.listen(connect, TOKEN, check, wait=0))
        try:
            await asyncio.wait_for(done.wait(), timeout)
        except TimeoutError:
            pass
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())
    return checks, sockets


def test_a_stream_event_makes_the_watcher_check():
    checks, (ws,) = run([[service(45, {"type": 10, "stream": {}})]])
    assert checks == [1]
    # only the login was sent: nothing is subscribed to
    assert ws.sent == [live_chat.auth_frame(TOKEN)]


def test_a_stream_notification_makes_the_watcher_check():
    checks, _ = run([[service(9, {"type": 1, "notification": {"type": 45001}})]])
    assert checks == [1]


@pytest.mark.parametrize("frame", [
    service(5, {"type": 1, "message": {}}),  # a message
    service(3, {"type": 2, "follow": {}}),  # a follow
    service(9, {"type": 1, "notification": {"type": 3002}}),  # another notification
    json.dumps({"t": 1, "d": json.dumps({"session": {}})}),  # logged in
    "not json",
])
def test_other_events_dont(frame):
    checks, _ = run([[frame]], timeout=0.3)
    assert checks == []


def test_events_in_a_batch_are_read():
    batch = json.dumps({"t": 10001, "d": [service(5, {"type": 1}), service(45, {"type": 10})]})
    checks, _ = run([[batch]])
    assert checks == [1]


def test_it_logs_in_again_after_the_connection_drops():
    checks, sockets = run([[None], [service(45, {"type": 10})]])
    assert checks == [1]
    assert sockets[0].closed
    assert sockets[1].sent == [live_chat.auth_frame(TOKEN)]


def test_it_stops_when_fansly_refuses_the_login(caplog):
    caplog.set_level("WARNING")
    error = json.dumps({"t": 0, "d": json.dumps({"code": 401})})
    checks, sockets = run([[error], [service(45, {"type": 10})]], timeout=0.3)
    assert checks == [] and not sockets[1].sent
    assert any("401" in r.getMessage() for r in caplog.records)


def test_drops_straight_after_the_login_wait_longer_each_time(monkeypatch):
    waits = []
    real_sleep = asyncio.sleep

    async def sleep(seconds):
        if 1 <= seconds < 3600:  # not the keep-alive's
            waits.append(seconds)
            if len(waits) >= 4:
                raise asyncio.CancelledError
        await real_sleep(0)

    monkeypatch.setattr(live_socket.asyncio, "sleep", sleep)

    async def connect():
        return Socket([None])

    async def go():
        await live_socket.listen(connect, TOKEN, lambda: None, wait=5, ping_interval=(3600, 3600))

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go())
    assert waits == [10, 20, 40, 80]


class Failing(Socket):
    async def send(self, frame):
        await super().send(frame)
        if self.fails_on in (None, frame):
            raise ConnectionResetError("gone")


@pytest.mark.parametrize("fails_on", [None, live_chat.PING], ids=["login", "keep-alive"])
def test_a_connection_that_cant_be_written_to_is_closed_and_made_again(fails_on):
    """A failed login left it open, and a failed keep-alive left the watcher waiting for nothing."""
    first, second = Failing([]), Socket([service(45, {"type": 10})])
    first.fails_on = fails_on
    made, checked = iter([first, second]), asyncio.Event()

    async def connect():
        return next(made)

    async def go():
        task = asyncio.create_task(live_socket.listen(connect, TOKEN, checked.set, wait=0, ping_interval=(0.01, 0.02)))
        try:
            await asyncio.wait_for(checked.wait(), 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())
    assert first.closed


@pytest.mark.parametrize("data", [5, "null", [7, None]])
def test_a_batch_of_an_unknown_form_is_passed_over(data):
    checks, _ = run([[json.dumps({"t": 10001, "d": data}), service(45, {"type": 10})]])
    assert checks == [1]


def test_a_dead_connection_is_noticed(monkeypatch):
    """Nothing arrives on it, not even its end, so aiohttp asks now and then whether it's still there."""
    import aiohttp

    asked = {}

    class Session:
        async def ws_connect(self, url, **options):
            asked.update(options)

    monkeypatch.setattr(aiohttp, "ClientSession", Session)
    asyncio.run(live_chat.aiohttp_connect("agent")())
    assert asked["heartbeat"]
