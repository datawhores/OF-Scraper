"""An OnlyFans livestream's chat: what's kept of it, for how long, and where it's shown in the recording."""

import asyncio
import contextlib
import json
import time
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import web

import ofscraper.main.open.load  # noqa: F401
import ofscraper.utils.paths.common as common_paths
from ofscraper.sites.onlyfans import live_agora, live_chat, site_socket

NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def profile(monkeypatch, tmp_path):
    monkeypatch.setattr(common_paths, "get_profile_path", lambda *a, **k: tmp_path)
    return tmp_path


def chat(clock=lambda: NOW):
    return live_chat.StreamChat(7, "creator_a", own_id=42, clock=clock)


def hear(room, **said):
    site_socket.dispatch(json.dumps(said), {key: [handler] for key, handler in room.handlers().items()})


def comment(number, text, **more):
    return {"comment_id": number, "comment": text, "stream_user_id": 7, "user": {"id": 3, "name": "Bob"}, **more}


def tip(number, amount, **more):
    return {"id": number, "amount": 1, "amount_human": amount, "stream_user_id": 7, "from_user": {"name": "Ann"}, **more}


def test_comments_and_tips_are_kept_once_and_private_ones_arent():
    room = chat()
    hear(room, stream_comment=comment(1, "<p>hi &amp; I <3 you</p>"))
    hear(room, stream_comment=comment(1, "sent again"))
    hear(room, stream_comment=comment(2, "secret", isPrivate=True))
    hear(room, stream_comment=comment(3, "another creator's", stream_user_id=8))
    hear(room, stream_comment=comment(4, "", giphy_id="x"))
    hear(room, stream_tips=tip(1, "$1,234.50", message="for you"))
    hear(room, stream_tips=tip(2, "$5.00", message="secret", isPrivate=True))
    hear(room, stream_tips={**tip(3, None), "amount": None})
    assert [f"{line.name}: {line.said}" for line in room.lines.values()] == [
        "Bob: hi & I <3 you", "Bob: GIF", "Ann: tipped $1,234.50 for you"]
    # of the private tip, the amount alone
    tips = room.records()[0]
    assert [(number, amount) for number, amount, _ in tips] == [("1", 1234.5), ("2", 5)]
    assert room.summary() == "2 comments, 2 tips of at least $1,239.50, the biggest $1,234.50"


def test_the_most_viewers_of_each_minute_are_kept(caplog):
    now = [NOW]
    room = chat(lambda: now[0])
    with caplog.at_level("INFO", logger="shared"):
        for total, later in ((10, 0), (30, 5), (20, 5), (12, 60)):
            now[0] += later
            hear(room, stream_look={"total": total, "stream_user_id": 7, "user": {"id": 3}})
        assert "lists this account" not in caplog.text
        hear(room, stream_look={"total": 13, "stream_user_id": 7, "user": {"id": 42}})
    assert [most for _, most in room.records()[1]] == [30, 13]
    assert "lists this account" in caplog.text


def test_the_tip_goal_is_kept_each_time_it_changes():
    now = [NOW]
    room = chat(lambda: now[0])

    def update(later, creator=7, **stream):
        now[0] += later
        hear(room, stream_update={"id": 1, "user": {"id": creator}, **stream})

    none = {"tipsGoal": None, "tipsGoalSum": None, "tipsGoalProgress": None}
    camera = {"tipsGoal": "<p>New camera</p>", "tipsGoalSum": 500}
    update(0, **none)
    update(1, likesCount=3)
    update(1, creator=8, **camera)
    assert room.records()[2] == []
    update(10, **camera, tipsGoalProgress=0)
    update(10, **camera, tipsGoalProgress=0)
    update(10, **camera, tipsGoalProgress="310.5")
    assert room.summary() == "0 comments, $310.50 of a tip goal of $500.00"
    update(10, **none)
    assert [goal[1:] for goal in room.records()[2]] == [("New camera", 500, 0), ("New camera", 500, 310.5), ("", 0, 0)]


def test_the_subtitles_show_each_line_at_its_place_in_the_video():
    lines = [live_chat.Line(NOW + 5, "Bob", "first"), live_chat.Line(NOW + 8, "Ann", "{b}", 5.0),
             live_chat.Line(NOW + 60, "Bob", "I <3 it"), live_chat.Line(NOW + 500, "Bob", "in the next file")]
    assert live_chat.subtitles(lines, NOW, length=400) == (
        "1\n00:00:05,000 --> 00:00:08,000\n<b>Bob</b> first\n\n"
        "2\n00:00:08,000 --> 00:00:15,000\n<b>Bob</b> first\n<b>Ann</b> tipped $5 (b)\n\n"
        "3\n00:00:15,000 --> 00:00:18,000\n<b>Ann</b> tipped $5 (b)\n\n"
        "4\n00:01:00,000 --> 00:01:10,000\n<b>Bob</b> I \uff1c3 it\n")


def test_only_the_newest_lines_are_on_screen():
    lines = [live_chat.Line(NOW + n / 10, "Bob", str(n)) for n in range(1, 10)]
    shown = live_chat.subtitles(lines, NOW).split("\n\n")[8]
    assert [line[-1] for line in shown.splitlines()[2:]] == ["6", "7", "8", "9"]


def test_the_chat_file_is_deleted_after_a_week_and_nothing_else(tmp_path, monkeypatch):
    video = tmp_path / "live.mp4"
    video.write_bytes(b"video")
    other = tmp_path / "other.srt"
    other.write_text("someone's own")
    room = chat()
    hear(room, stream_comment=comment(1, "hi"))
    room.save({video: NOW - 5}, [video])
    saved = tmp_path / "live.srt"
    assert "hi" in saved.read_text(encoding="utf-8")
    live_chat.delete_old()
    assert saved.exists()
    week = time.time() + live_chat.KEPT_DAYS * 86400 + 1
    monkeypatch.setattr(live_chat.time, "time", lambda: week)
    live_chat.delete_old()
    assert not saved.exists() and video.exists() and other.exists()
    assert json.loads((tmp_path / live_chat.FILES).read_text()) == {}


def test_a_chat_file_on_a_drive_that_is_away_is_deleted_later(tmp_path):
    away = tmp_path / "drive" / "live.srt"
    (tmp_path / live_chat.FILES).write_text(json.dumps({str(away): 1}))
    live_chat.delete_old()
    away.parent.mkdir()
    away.write_text("hi")
    live_chat.delete_old()
    assert not away.exists()


def test_a_quiet_stream_leaves_no_file(tmp_path):
    chat().save({tmp_path / "live.mp4": NOW}, [tmp_path / "live.mp4"])
    assert list(tmp_path.iterdir()) == []


def test_the_control_channel_is_only_onlyfans():
    def found(**sbp):
        return live_agora.credentials({"message": {"success": True, "sbp": sbp, "agora_cred": {
            "app_id": "a", "channel": "c", "token": "t", "user_id": 1}}}).control

    ours = {"endpoint": "wss://ws2-sbp.onlyfans.com/ws/", "token": "k", "sbp_session": "s"}
    assert found(**ours) == ours
    assert found() is None and found(**{**ours, "token": ""}) is None
    for elsewhere in ("ws://ws2-sbp.onlyfans.com/", "wss://onlyfans.com.example.net/"):
        assert found(**{**ours, "endpoint": elsewhere}) is None


def test_joining_only_says_what_the_site_says(monkeypatch):
    monkeypatch.setattr(live_chat, "PING_EVERY", 0.01)
    heard = []

    async def handler(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"msg_type": "ping"})
        async for message in ws:
            heard.append(json.loads(message.data))
        return ws

    async def run():
        app = web.Application()
        app.router.add_get("/", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        control = {"endpoint": f"http://127.0.0.1:{port}/", "token": "k", "sbp_session": "s"}
        async with aiohttp.ClientSession() as http:
            async with live_chat.staying_joined(http, control, "ua"):
                await asyncio.sleep(0.2)
            await asyncio.sleep(0.05)
            # one that can't be reached doesn't matter to the recording
            async with live_chat.staying_joined(http, {**control, "endpoint": "http://127.0.0.1:1/"}, "ua"):
                await asyncio.sleep(0.05)
        await runner.cleanup()

    asyncio.run(run())
    kinds = [message["msg_type"] for message in heard]
    assert heard[0]["token"] == "k" and kinds[0] == "session.connect" and kinds[-1] == "session.destroy"
    assert set(kinds) == {"session.connect", "pong", "ping", "session.destroy"}


def test_each_file_knows_when_it_started(tmp_path):
    clock = SimpleNamespace(now=100.0)
    writer = live_agora.MkvWriter(tmp_path / "live.mkv", clock=lambda: clock.now)
    before = time.time()
    clock.now += 11
    for n in range(3):
        writer.add("audio", live_agora.EncodedFrame("opus", b"\xf8\xff\xfe", 48000 * n))
        clock.now += live_agora.AUDIO_ONLY_AFTER_SECONDS
    writer.close()
    (start,) = writer.starts.values()
    assert abs(start - before) < 5
    assert list(writer.starts) == writer.paths


def test_handlers_are_only_called_while_wanted():
    seen, handlers = [], {"a": [lambda value: seen.append(("always", value))]}
    with contextlib.suppress(KeyError), site_socket.also(handlers, {"a": lambda v: seen.append(("also", v)), "b": seen.append}):
        site_socket.dispatch('{"a": 1, "b": 2}', handlers)
        raise KeyError
    site_socket.dispatch('{"a": 3, "b": 4}', handlers)
    assert seen == [("always", 1), ("also", 1), 2, ("always", 3)]
