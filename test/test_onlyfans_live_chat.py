"""An OnlyFans livestream's chat: what's kept of it, for how long, and where it's shown in the recording."""

import asyncio
import contextlib
import json
import time
from types import SimpleNamespace

import pytest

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
    assert room.summary() == "2 comments, at least $1,239.50 in tips, the most at once $1,234.50"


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


def test_minutes_after_the_stream_ended_arent_kept_as_empty():
    """The recorder waits a few minutes for the creator to come back; nobody watches a stream that's over."""
    now = [NOW]
    room = chat(lambda: now[0])
    for total in (0, 30, 0, 0):
        hear(room, stream_look={"total": total, "stream_user_id": 7, "user": {"id": 3}})
        now[0] += 60
    room.ended = NOW + 125
    assert [most for _, most in room.records()[1]] == [0, 30]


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


class OnlyFans:
    """A live stream's comments and viewers, a page at a time, newest first."""

    def __init__(self):
        self.comments, self.viewers, self.asked, self.status = [], [], [], 200

    @contextlib.asynccontextmanager
    async def requests_async(self, url=None, **_):
        path, _, query = url.partition("?")
        ask = dict(part.split("=") for part in query.split("&"))
        kind = path.rsplit("/", 1)[1]
        assert path.endswith(f"/streams/11/{kind}")
        self.asked.append((kind, int(ask["offset"])))
        rows = self.comments[::-1] if kind == "comments" else self.viewers
        start, size = int(ask["offset"]), int(ask["limit"])

        async def reply():
            return {"list": rows[start:start + size], "hasMore": len(rows) > start + size}

        yield SimpleNamespace(status=self.status, json_=reply)


def look(room, site, times=1):
    async def run():
        room._source = (site, 11)
        for _ in range(times):
            await room._read_comments()
            await room._read_viewers()

    asyncio.run(run())


def test_the_comments_are_read_with_their_own_times_and_kept_once(monkeypatch):
    monkeypatch.setattr(live_chat, "PAGE", 2)
    site, room = OnlyFans(), chat()
    site.comments = [comment(n, f"before {n}", timestamp=NOW - 100 + n) for n in range(5)]
    look(room, site)
    # the older pages are from before the recording
    assert [line.text for line in room.lines.values()] == ["before 3", "before 4"]
    site.comments += [comment(n, f"new {n}", timestamp=NOW - 10 + n) for n in range(5, 9)]
    hear(room, stream_comment=comment(8, "new 8"))
    look(room, site, 2)
    assert sorted(line.text for line in room.lines.values()) == ["before 3", "before 4", "new 5", "new 6", "new 7", "new 8"]
    assert room.lines["comment", "5"].at == NOW - 5
    assert room.lines["comment", "8"].at == NOW  # when the socket told about it


def test_the_viewers_are_counted_over_all_pages(monkeypatch, caplog):
    monkeypatch.setattr(live_chat, "PAGE", 2)
    site, room = OnlyFans(), chat()
    site.viewers = [{"id": n} for n in range(5)]
    look(room, site)
    assert [most for _, most in room.records()[1]] == [5]
    with caplog.at_level("INFO", logger="shared"):
        site.viewers.append({"id": 42})
        look(room, site)
    assert "lists this account" in caplog.text


def test_what_was_tipped_since_the_last_look_is_kept_and_only_once():
    room = chat()
    for total in (100, 100, 105, 105):  # what's there at first came before the recording
        room.details({"tipsSumm": total})
    assert [(key, amount) for key, amount, _ in room.records()[0]] == [("total:105.00", 5)]
    assert [f"{line.name} {line.said}" for line in room.lines.values()] == ["Tips +$5, $105 in all"]
    # the socket told about one, before and after OnlyFans added it to the total
    hear(room, stream_tips=tip(1, "$20.00"))
    room.details({"tipsSumm": 105})
    room.details({"tipsSumm": 125})
    assert [amount for _, amount, _ in room.records()[0]] == [5, 20]
    room.details({"tipsSumm": 135.5})
    assert [amount for _, amount, _ in room.records()[0]] == [5, 20, 10.5]
    assert room.summary() == "0 comments, at least $35.50 in tips, the most at once $20"


def test_a_stream_that_doesnt_answer_is_asked_less_and_less(monkeypatch):
    site, room, waits = OnlyFans(), chat(), []
    site.status = 403
    real = asyncio.sleep

    async def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 6:
            site.status = 200
        if len(waits) == 7:
            raise asyncio.CancelledError
        await real(0)

    async def run():
        with contextlib.suppress(asyncio.CancelledError):
            await room.follow(site, 11)

    monkeypatch.setattr(live_chat.asyncio, "sleep", sleep)
    asyncio.run(run())
    assert waits == [60, 120, 240, 300, 300, 300, 30]
    assert [kind for kind, _ in site.asked] == ["comments"] * 7 + ["viewers"]


def test_joining_never_opens_the_channel_that_lists_a_viewer():
    message = {"message": {"success": True, "agora_cred": {"app_id": "a", "channel": "c", "token": "t", "user_id": 1},
               "sbp": {"endpoint": "wss://ws2-sbp.onlyfans.com/ws/", "token": "k", "sbp_session": "s"}}}
    assert "sbp" not in repr(live_agora.credentials(message))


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


@pytest.mark.parametrize("shown, answered, waits", [
    (False, True, [30, 30]), (True, True, [10, 10]), (True, False, [20, 40]),
])
def test_comments_are_read_more_often_only_while_theyre_shown(monkeypatch, shown, answered, waits):
    chat, slept = live_chat.StreamChat(1, "ann", shown=shown), []

    async def comments():
        return answered

    async def viewers():
        return 1

    async def sleep(seconds):
        slept.append(seconds)
        if len(slept) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(chat, "_read_comments", comments)
    monkeypatch.setattr(chat, "_read_viewers", viewers)
    monkeypatch.setattr(live_chat.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(chat.follow(None, 5))
    assert slept == waits


def test_a_total_that_isnt_known_yet_isnt_counted_as_nothing():
    room = chat()
    for total in (None, 100, None, 105):  # the 100 came before the recording
        room.details({"tipsSumm": total})
    assert [amount for _, amount, _ in room.records()[0]] == [5]


def test_entries_without_an_id_are_all_kept():
    room = chat()
    hear(room, stream_comment=comment(None, "one"))
    hear(room, stream_comment=comment(None, "two"))
    hear(room, stream_tips=tip(None, "$5.00"))
    assert [line.said for line in room.lines.values()] == ["one", "two", "tipped $5"]


def test_the_last_look_waits_for_the_one_that_is_going_on():
    room, site, now, most = chat(), OnlyFans(), [0], [0]
    page = room._page

    async def slow(url, offset):
        now[0] += 1
        most[0] = max(most[0], now[0])
        await asyncio.sleep(0.02)
        now[0] -= 1
        return await page(url, offset)

    async def run():
        room._page, room._source = slow, (site, 11)
        site.comments = [comment(1, "one")]
        await asyncio.gather(room._read_comments(), room.last_look())

    asyncio.run(run())
    assert most == [1] and len(room.lines) == 1


def test_the_list_of_chat_files_survives_a_full_disk(monkeypatch):
    live_chat._keep({"a.srt": 5.0})

    def full(self, *args, **kwargs):
        with open(self, "w") as file:
            file.write("{")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(live_chat.pathlib.Path, "write_text", full)
    with pytest.raises(OSError):
        live_chat._keep({"a.srt": 5.0, "b.srt": 6.0})
    assert live_chat._kept() == {"a.srt": 5.0}
    assert [path.name for path in live_chat._files().parent.glob("*live_chat*")] == [live_chat.FILES]


def test_two_runs_can_write_the_list_of_chat_files_at_once(monkeypatch):
    replace = live_chat.os.replace

    def another_run_first(new, old):
        monkeypatch.setattr(live_chat.os, "replace", replace)
        live_chat._keep({"theirs.srt": 1.0})
        replace(new, old)

    monkeypatch.setattr(live_chat.os, "replace", another_run_first)
    live_chat._keep({"ours.srt": 2.0})
    assert live_chat._kept() == {"ours.srt": 2.0}


def test_what_came_at_the_same_moment_is_all_in_the_file(tmp_path):
    room = chat()
    for number, text in enumerate(("one", "two", "three")):
        hear(room, stream_comment=comment(number + 1, text, timestamp=NOW))
    hear(room, stream_tips=tip(9, "$5.00"))
    room.save({tmp_path / "live.mkv": NOW - 5}, [tmp_path / "live.mkv"])
    text = (tmp_path / "live.srt").read_text(encoding="utf-8")
    assert [text.index(said) for said in ("one", "two", "three", "tipped $5")] == sorted(text.index(said) for said in ("one", "two", "three", "tipped $5"))
