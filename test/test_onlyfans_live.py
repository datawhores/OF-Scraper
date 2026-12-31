"""OnlyFans livestream recording: who is live, when to stop, and the app glue.

No request goes to OnlyFans: the recording itself (``live_agora.capture``) is
replaced where the glue is tested. Unless a test says otherwise, joining fails.
"""

import asyncio
import contextlib
import datetime
import threading
from types import SimpleNamespace

import pytest

import ofscraper.managers.manager as manager
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.paths.common as common_paths
import ofscraper.utils.settings as settings
import ofscraper.utils.system.ffmpeg as ffmpeg_finder
from ofscraper.utils.live import runtime as shared
from ofscraper.sites.onlyfans import live, live_agora

AUTH = {"auth_id": "12345", "sess": "s" * 30, "auth_uid": "", "user_agent": "UA/1", "x-bc": "b" * 40}


# ------------------------------------------------------------------ who is live

def test_only_subscriptions_with_a_stream_count_as_live():
    pages = [
        [{"id": 1, "username": "creator_a", "hasStream": True},
         {"id": 2, "username": "creator_b", "hasStream": False}],
        [{"id": 3, "username": "creator_c"},
         {"id": 4, "username": "creator_d", "hasStream": True}],
    ]
    assert live.live_subscriptions(pages) == [
        {"accountId": 1, "username": "creator_a"},
        {"accountId": 4, "username": "creator_d"},
    ]


def test_a_creator_listed_twice_is_recorded_once():
    pages = [
        [{"id": 1, "username": "creator_a", "hasStream": True}],
        [{"id": 1, "username": "creator_a", "hasStream": True},
         {"username": "creator_e", "hasStream": True}],
    ]
    assert live.live_subscriptions(pages) == [
        {"accountId": 1, "username": "creator_a"},
        {"accountId": "creator_e", "username": "creator_e"},
    ]


def test_live_creators_go_through_the_usual_username_selection():
    online = live.live_subscriptions([[
        {"id": 1, "username": "creator_a", "hasStream": True},
        {"id": 4, "username": "creator_d", "hasStream": True},
    ]])
    assert shared.select_streams(online, ["Creator_D"], None) == [{"accountId": 4, "username": "creator_d"}]
    assert shared.select_streams(online, None, ["creator_a"]) == [{"accountId": 4, "username": "creator_d"}]


@pytest.mark.parametrize("data, expected", [
    ({"isActive": True, "isFinished": False}, True),
    ({"isActive": True, "isFinished": True}, False),
    ({"isActive": False}, False),
    ({"error": {"code": 0}}, False),
    ([], None),
    (None, None),
])
def test_stream_is_active(data, expected):
    assert live.stream_is_active(data) is expected


class Response:
    def __init__(self, status, data=None, error=None):
        self.status = status
        self.data = data
        self.error = error

    async def json_(self):
        if self.error:
            raise self.error
        return self.data


class Client:
    def __init__(self, response):
        self.response = response
        self.urls = []

    @contextlib.asynccontextmanager
    async def requests_async(self, url=None, **kwargs):
        self.urls.append(url)
        yield self.response


class PagedClient(Client):
    def __init__(self, *responses):
        super().__init__(iter(responses))

    @contextlib.asynccontextmanager
    async def requests_async(self, url=None, **kwargs):
        self.urls.append(url)
        yield next(self.response)


@pytest.mark.parametrize("response, expected", [
    (Response(200, {"isActive": True}), True),
    (Response(200, {"isActive": True, "isFinished": True}), False),
    (Response(404), False),
    (Response(500), None),
    (Response(200, error=ValueError("not json")), None),
])
def test_still_live_asks_the_creators_active_stream(response, expected):
    client = Client(response)
    assert asyncio.run(live.still_live(client, "creator_a")) is expected
    assert client.urls == ["https://onlyfans.com/api2/v2/users/creator_a/streams/active?view=full_with_check"]


def test_recording_path_mirrors_the_fansly_layout(tmp_path):
    when = datetime.datetime(2026, 11, 23, 8, 5, 9, tzinfo=datetime.timezone.utc)
    assert live.recording_path(tmp_path, "creator_a", when) == (
        tmp_path / "OnlyFans" / "creator_a" / "Livestreams" / "creator_a_20261123_080509_live.mkv"
    )


def test_recording_path_stays_in_the_save_folder(tmp_path):
    when = datetime.datetime(2026, 11, 23, 8, 5, 9, tzinfo=datetime.timezone.utc)
    out = live.recording_path(tmp_path, "../creator_a.", when)
    assert out.resolve().is_relative_to((tmp_path / "OnlyFans").resolve())
    assert ".." not in out.parts


# ------------------------------------------------------------------ app glue

@pytest.fixture
def onlyfans_settings(monkeypatch, tmp_path):
    async def no_pushes(c, path, on_push):
        await asyncio.Event().wait()

    monkeypatch.setattr(live.live_push, "listen", no_pushes)

    def apply(**values):
        real = settings.get_settings()
        stub = SimpleNamespace(**{
            **dict(real),
            "site": "onlyfans",
            "usernames": None,
            "excluded_username": None,
            "live": False,
            "live_watch": False,
            "live_interval": None,
            "live_max": None,
            "live_chat": False,
            "username_search": None,
            "userlist": None,
            "blacklist": None,
            **values,
        })
        monkeypatch.setattr(settings, "get_settings", lambda: stub)
        monkeypatch.setattr(settings, "get_args", lambda copy=False: stub)
        return stub

    import ofscraper.utils.auth.file as auth_file

    monkeypatch.setattr(auth_file, "read_auth", lambda: dict(AUTH))
    monkeypatch.setattr(common_paths, "get_save_location", lambda *a, **k: str(tmp_path))
    monkeypatch.setattr(ffmpeg_finder, "get_ffmpeg", lambda: "ffmpeg")
    return apply

@pytest.fixture(autouse=True)
def database(monkeypatch, tmp_path):
    """The creator's database: a file of the test's own, never the real one."""
    import ofscraper.classes.placeholder as placeholder

    path = tmp_path / "db" / "user_data.db"
    monkeypatch.setattr(placeholder.databasePlaceholder, "databasePathHelper", lambda *a: path)
    return path


def saved_streams(path):
    import ofscraper.db.operations_.livestreams as livestreams

    return asyncio.run(livestreams.get_livestreams(model_id=1, db_path=path)) if path.exists() else []


@pytest.fixture(autouse=True)
def joining_fails(monkeypatch):
    async def capture(c, **kwargs):
        raise live_agora.NotJoined("not in tests")

    monkeypatch.setattr(live_agora, "capture", capture)
    # the MP4 conversion is tested in test_onlyfans_live_agora.py
    monkeypatch.setattr(live_agora, "to_mp4", lambda ffmpeg, path: None)


def install_session(monkeypatch, client, model_manager=None):
    @contextlib.asynccontextmanager
    async def aget_ofsession(*args, **kwargs):
        yield client

    monkeypatch.setattr(
        manager,
        "Manager",
        SimpleNamespace(
            session=SimpleNamespace(
                aget_ofsession=aget_ofsession, aget_subscription_session=aget_ofsession
            ),
            model_manager=model_manager,
        ),
    )


@pytest.mark.parametrize("use_model_id", [False, True])
def test_live_records_each_selected_live_creator_once(monkeypatch, onlyfans_settings, tmp_path, use_model_id):
    onlyfans_settings(live=True, usernames=["creator_a", "creator_d"])
    install_session(monkeypatch, Client(Response(200, {"isActive": False})))

    async def online(c, checks=None):
        return live.live_subscriptions([[
            {"id": 1, "username": "creator_a", "hasStream": True},
            {"id": 2, "username": "creator_b", "hasStream": True},
            {"id": 4, "username": "creator_d", "hasStream": True},
        ]])

    if use_model_id:
        import ofscraper.utils.config.file as config_file
        monkeypatch.setattr(config_file, "open_config", lambda: {
            "live_options": {"dir_format": "{sitename}/{model_id}/Livestreams"}})

    recorded = []
    reads = []
    import ofscraper.utils.auth.file as auth_file

    monkeypatch.setattr(auth_file, "read_auth", lambda: reads.append(1) or dict(AUTH))

    async def capture(c, username, user_id, out, user_agent, **kwargs):
        recorded.append((username, user_id, out.parent, out.suffix, user_agent))
        return [out]

    monkeypatch.setattr(live, "get_online_streams", online)
    monkeypatch.setattr(live_agora, "capture", capture)
    asyncio.run(live.run(False, asyncio.Event()))
    folder = tmp_path / "OnlyFans"
    assert sorted(recorded) == [
        ("creator_a", 1, folder / ("1" if use_model_id else "creator_a") / "Livestreams", ".mkv", "UA/1"),
        ("creator_d", 4, folder / ("4" if use_model_id else "creator_d") / "Livestreams", ".mkv", "UA/1"),
    ]
    assert len(reads) == 2  # auth.json is read for each recording


def test_a_recording_is_converted_and_uses_the_sessions_proxy(monkeypatch, onlyfans_settings):
    from ofscraper.managers.sessionmanager.sessionmanager import sessionManager

    onlyfans_settings(live=True)
    install_session(monkeypatch, sessionManager(proxy="http://proxy.invalid:8080"))
    monkeypatch.setattr(live, "active_stream", lambda c, username: asyncio.sleep(0, {}))

    async def online(c, checks=None):
        return [{"accountId": 1, "username": "creator_a"}]

    proxies = []
    converted = []

    async def capture(c, out, proxy, **kwargs):
        proxies.append(proxy)
        return [out]

    monkeypatch.setattr(live, "get_online_streams", online)
    monkeypatch.setattr(live_agora, "capture", capture)
    monkeypatch.setattr(live_agora, "to_mp4",
                        lambda ffmpeg, path: converted.append((ffmpeg, path.suffix)) or path.with_suffix(".mp4"))
    asyncio.run(live.run(False, asyncio.Event()))
    assert proxies == ["http://proxy.invalid:8080"]
    assert converted == [("ffmpeg", ".mkv")]


def two_live_creators(monkeypatch):
    install_session(monkeypatch, Client(Response(404)))

    async def online(c, checks=None):
        return [{"accountId": 1, "username": "creator_a"}, {"accountId": 2, "username": "creator_b"}]

    monkeypatch.setattr(live, "get_online_streams", online)


@pytest.mark.parametrize("chosen", [True, False])
def test_live_chat_saves_the_tips_goal_and_viewers_of_a_recording(monkeypatch, onlyfans_settings, database, chosen):
    import ofscraper.db.operations_.livestream_chat as livestream_chat

    onlyfans_settings(live=True, live_chat=chosen)
    monkeypatch.setattr(live.live_chat, "LOOK_EVERY", 0.01)
    monkeypatch.setattr(live.site_socket, "listen", None)  # --live opens no socket, for the chat either
    stream = {**STREAM, "tipsGoal": "New camera", "tipsGoalSum": 500, "tipsGoalProgress": 310.5, "tipsSumm": 100}

    async def capture(c, out, chat, **kwargs):
        assert bool(chat) is chosen
        await asyncio.sleep(0.05)
        stream["tipsSumm"] = 120
        async with asyncio.timeout(10):
            while chat and not (chat.tips and chat.viewers and chat.lines):
                await asyncio.sleep(0.01)
        return [out]

    monkeypatch.setattr(live, "active_stream", lambda c, username: asyncio.sleep(0, dict(stream)))
    # both lists look alike here: one person who commented and is watching
    seen = {"list": [{"id": 3, "comment_id": 1, "comment": "hi", "stream_user_id": 1, "user": {"name": "Bob"}}], "hasMore": False}
    install_session(monkeypatch, Client(Response(200, seen)))

    async def online(c, checks=None):
        return [{"accountId": 1, "username": "creator_a"}]

    monkeypatch.setattr(live, "get_online_streams", online)
    monkeypatch.setattr(live_agora, "capture", capture)
    asyncio.run(live.run(False, asyncio.Event()))
    assert len(saved_streams(database)) == 1
    goals = asyncio.run(livestream_chat.get_livestream_goals(model_id=1, db_path=database))
    assert [(g["stream_id"], g["text"], g["goal"], g["progress"]) for g in goals] == (
        [(11, "New camera", 500, 310.5)] if chosen else [])
    tips = asyncio.run(livestream_chat.get_livestream_tips(model_id=1, db_path=database))
    viewers = asyncio.run(livestream_chat.get_livestream_viewers(model_id=1, db_path=database))
    assert [(t["stream_id"], t["tip_id"], t["amount"]) for t in tips] == ([(11, "total:120.00", 20)] if chosen else [])
    assert [(v["stream_id"], v["viewers"]) for v in viewers] == ([(11, 1)] if chosen else [])
    assert b"Bob" not in database.read_bytes()


def test_with_chat_the_stream_is_read_while_it_records_and_not_after(monkeypatch):
    monkeypatch.setattr(live.live_chat, "LOOK_EVERY", 0)
    asked, followed = [], []

    async def active(c, username):
        asked.append(1)
        return {"id": 11, "tipsGoal": "", "tipsGoalSum": 500, "tipsGoalProgress": min(20 * (len(asked) - 1), 40)}

    async def follow(self, c, stream_id):
        followed.append(stream_id)
        try:
            await asyncio.Event().wait()
        finally:
            followed.append("stopped")

    async def watch():
        chat = live.live_chat.StreamChat(1, "creator_a")
        recorded = live._Recorded(None, "creator_a", chat)
        async with asyncio.timeout(10):
            while len(chat.goals) < 3:
                await asyncio.sleep(0)
        recorded.over()
        await asyncio.sleep(0.01)
        return [goal[1:] for goal in chat.goals]

    monkeypatch.setattr(live, "active_stream", active)
    monkeypatch.setattr(live.live_chat.StreamChat, "follow", follow)
    assert asyncio.run(watch()) == [("", 500, 0), ("", 500, 20), ("", 500, 40)]
    assert followed == [11, "stopped"]


def test_a_stream_that_cant_be_joined_warns_once_and_is_tried_again(monkeypatch, onlyfans_settings, caplog):
    onlyfans_settings(live_watch=True, live_interval=10)
    install_session(monkeypatch, Client(Response(404)))
    stop = asyncio.Event()
    tries = []

    async def online(c, checks=None):
        return [{"accountId": 1, "username": "creator_a"}]

    async def capture(c, **kwargs):
        tries.append(1)
        if len(tries) == 3:
            stop.set()
        raise live_agora.NotJoined("no edge")

    monkeypatch.setattr(live, "get_online_streams", online)
    monkeypatch.setattr(live_agora, "capture", capture)

    class FastWatcher(shared.LiveWatcher):
        def __init__(self, fetch_online, record, **kwargs):
            super().__init__(fetch_online, record, **{**kwargs, "interval": 0.01, "jitter": 0})

    monkeypatch.setattr(shared, "LiveWatcher", FastWatcher)
    with caplog.at_level("WARNING", logger="shared"):
        asyncio.run(asyncio.wait_for(live.run(True, stop), timeout=10))
    assert len(tries) >= 3
    assert caplog.text.count("creator_a: couldn't join the livestream: no edge") == 1


def test_a_listed_stream_without_video_is_explained_once(monkeypatch, onlyfans_settings, caplog):
    """The subscription list can still show a stream that's over: "Live now", and then nothing."""
    onlyfans_settings(live_watch=True, live_interval=10)
    install_session(monkeypatch, Client(Response(404)))
    stop = asyncio.Event()
    tries = []

    async def online(c, checks=None):
        return [{"accountId": 1, "username": "creator_a"}]

    async def capture(c, **kwargs):
        tries.append(1)
        if len(tries) == 3:
            stop.set()
        return []

    monkeypatch.setattr(live, "get_online_streams", online)
    monkeypatch.setattr(live_agora, "capture", capture)

    class FastWatcher(shared.LiveWatcher):
        def __init__(self, fetch_online, record, **kwargs):
            super().__init__(fetch_online, record, **{**kwargs, "interval": 0.01, "jitter": 0})

    monkeypatch.setattr(shared, "LiveWatcher", FastWatcher)
    with caplog.at_level("INFO", logger="shared"):
        asyncio.run(asyncio.wait_for(live.run(True, stop), timeout=10))
    assert len(tries) >= 3
    assert caplog.text.count("creator_a: nothing was recorded") == 1
    assert "Finished OnlyFans livestream recording" not in caplog.text


def restarting_stream(monkeypatch, second):
    """creator_a's stream 11 ends and 12 starts while it's recorded: the
    recorder's connection drops then. ``second`` is what recording 12 does.
    Returns the files that were recorded into and the ones converted."""
    now = {"id": 11}
    client = Client(Response(200, {"isActive": True, "id": 11}))
    client.response.json_ = lambda: asyncio.sleep(0, dict(now, isActive=True))
    install_session(monkeypatch, client)
    outs, converted = [], []

    async def online(c, checks=None):
        return [{"accountId": 1, "username": "creator_a"}]

    async def capture(c, out, same_stream, **kwargs):
        outs.append(out)
        if len(outs) > 1:
            return await second(out, same_stream)
        await asyncio.sleep(0)
        assert await same_stream()
        now["id"] = 12
        assert not await same_stream()
        return [out]

    paths = iter(["one.mkv", "two.mkv", "three.mkv"])
    monkeypatch.setattr(live, "recording_path", lambda folder, *a, **k: live.pathlib.Path(folder) / next(paths))
    monkeypatch.setattr(live, "get_online_streams", online)
    monkeypatch.setattr(live_agora, "capture", capture)
    monkeypatch.setattr(live_agora, "to_mp4", lambda ffmpeg, path: converted.append(path.name))
    asyncio.run(live.run(False, asyncio.Event()))
    return [p.name for p in outs], converted


def test_a_stream_started_right_after_another_gets_its_own_file(monkeypatch, onlyfans_settings, database):
    onlyfans_settings(live=True)

    async def second(out, same_stream):
        assert await same_stream()
        return [out]

    assert restarting_stream(monkeypatch, second) == (["one.mkv", "two.mkv"],) * 2
    first, last = saved_streams(database)
    assert (first["stream_id"], last["stream_id"]) == (11, 12)
    # the second one was still on when its recording ended
    assert first["finished_at"] and not last["finished_at"]


STREAM = {"id": 11, "isActive": True, "isOpened": True, "price": 10, "startedAt": "2026-12-22T02:52:02+00:00",
          "description": "<p>Hi <b>all</b></p>", "rawDescription": "Hi all"}


def record_one(monkeypatch, *answers, stopped=False, recorded=True):
    """Record creator_a's stream, described by ``answers`` in turn. Returns what was converted."""
    answers = iter(answers)
    monkeypatch.setattr(live, "active_stream", lambda c, username: asyncio.sleep(0, next(answers)))
    install_session(monkeypatch, Client(Response(404)))
    converted = []

    async def online(c, checks=None):
        return [{"accountId": 1, "username": "creator_a"}]

    async def capture(c, out, stop, **kwargs):
        if stopped:
            stop.set()
        return [out] if recorded else None

    monkeypatch.setattr(live, "get_online_streams", online)
    monkeypatch.setattr(live_agora, "capture", capture)
    monkeypatch.setattr(live_agora, "to_mp4", lambda ffmpeg, path: converted.append(path))
    asyncio.run(live.run(False, asyncio.Event()))
    return converted


@pytest.mark.parametrize("last_answer, stopped, finished", [
    # OnlyFans has nothing more to say about a stream that's over
    ({}, False, True),
    (STREAM, False, False),
    ({}, True, False),
    ({**STREAM, "isFinished": True, "finishedAt": "2026-12-22T03:00:00+00:00"}, False, "2026-12-22T03:00:00+00:00"),
])
def test_a_recorded_streams_details_are_saved_in_the_database(
    monkeypatch, onlyfans_settings, database, last_answer, stopped, finished
):
    onlyfans_settings(live=True)
    assert record_one(monkeypatch, STREAM, last_answer, stopped=stopped)
    (row,) = saved_streams(database)
    ended = row.pop("finished_at")
    assert ended == finished if isinstance(finished, str) else bool(ended) is finished
    assert row == {"stream_id": 11, "text": "Hi all", "price": 10, "paid": 1,
                   "created_at": STREAM["startedAt"], "duration": None, "views_count": None, "model_id": 1}


def test_a_stream_ended_when_its_last_picture_came_not_after_the_wait(monkeypatch, onlyfans_settings, database):
    onlyfans_settings(live=True)
    monkeypatch.setattr(live, "active_stream", lambda c, username: asyncio.sleep(0, next(answers)))
    answers = iter([STREAM, {}])
    install_session(monkeypatch, Client(Response(404)))

    async def online(c, checks=None):
        return [{"accountId": 1, "username": "creator_a"}]

    async def capture(c, out, ended, **kwargs):
        ended(1_800_000_000.0)
        return [out]

    monkeypatch.setattr(live, "get_online_streams", online)
    monkeypatch.setattr(live_agora, "capture", capture)
    monkeypatch.setattr(live_agora, "to_mp4", lambda ffmpeg, path: None)
    asyncio.run(live.run(False, asyncio.Event()))
    assert saved_streams(database)[0]["finished_at"].startswith("2027-01-15T08:00:00")


def test_the_length_is_the_recordings_and_the_views_are_read_while_its_on(monkeypatch, onlyfans_settings, database):
    import av

    onlyfans_settings(live=True)
    monkeypatch.setattr(live, "_LOOK_EVERY", 0.01)
    views = iter(range(3, 1000))
    on = [True]
    monkeypatch.setattr(live, "active_stream", lambda c, username: asyncio.sleep(
        0, {**STREAM, "viewsCount": next(views)} if on[0] else {}))
    install_session(monkeypatch, Client(Response(404)))

    async def online(c, checks=None):
        return [{"accountId": 1, "username": "creator_a"}]

    async def capture(c, out, **kwargs):
        out.parent.mkdir(parents=True)
        with av.open(str(out), "w") as video:
            sound = video.add_stream("pcm_s16le", rate=8000, layout="mono")
            frame = av.AudioFrame(format="s16", layout="mono", samples=16000)
            frame.sample_rate = 8000
            video.mux(sound.encode(frame))
            video.mux(sound.encode(None))
        while next(views) < 8:
            await asyncio.sleep(0.02)
        on[0] = False
        return [out]

    monkeypatch.setattr(live, "get_online_streams", online)
    monkeypatch.setattr(live_agora, "capture", capture)
    asyncio.run(live.run(False, asyncio.Event()))
    (row,) = saved_streams(database)
    assert row["duration"] == 2
    # not the 3 it began with: the last count given before it was over
    assert row["views_count"] > 3


def test_a_stream_nothing_was_recorded_of_isnt_saved(monkeypatch, onlyfans_settings, database):
    onlyfans_settings(live=True)
    record_one(monkeypatch, STREAM, recorded=False)
    assert not saved_streams(database)


def test_a_broken_database_doesnt_lose_the_recording(monkeypatch, onlyfans_settings, database, caplog):
    onlyfans_settings(live=True)
    database.mkdir(parents=True)
    with caplog.at_level("WARNING", logger="shared"):
        assert record_one(monkeypatch, STREAM, {})
    assert "creator_a: couldn't save the livestream's details in the database" in caplog.text


def test_the_first_recording_is_kept_when_the_next_stream_cant_be_joined(monkeypatch, onlyfans_settings):
    onlyfans_settings(live=True)

    async def second(out, same_stream):
        raise live_agora.NotJoined("refused")

    assert restarting_stream(monkeypatch, second) == (["one.mkv", "two.mkv"], ["one.mkv"])


@pytest.mark.parametrize("answer, reason", [
    ({"isActive": True, "price": 10, "isOpened": False}, "this stream costs $10 to join"),
    ({"isActive": True, "price": 7.5, "isOpened": False}, "this stream costs $7.50 to join"),
    # paid for, free, or no usable answer: the refusal itself is all there is to say
    ({"isActive": True, "price": 10, "isOpened": True}, "refused"),
    ({"isActive": True, "price": 0, "isOpened": False}, "refused"),
    ({"isActive": True}, "refused"),
    ([], "refused"),
])
def test_a_stream_that_isnt_paid_for_says_what_it_costs(monkeypatch, onlyfans_settings, caplog, answer, reason):
    onlyfans_settings(live=True)
    client = Client(Response(200, answer))
    install_session(monkeypatch, client)

    async def online(c, checks=None):
        return [{"accountId": 1, "username": "creator_a"}]

    async def capture(c, **kwargs):
        raise live_agora.NotJoined("refused")

    monkeypatch.setattr(live, "get_online_streams", online)
    monkeypatch.setattr(live_agora, "capture", capture)
    with caplog.at_level("WARNING", logger="shared"):
        asyncio.run(live.run(False, asyncio.Event()))
    assert f"creator_a: couldn't join the livestream: {reason}" in caplog.text
    assert len(set(client.urls)) == 1


# ------------------------------------------------------------------ search, caching & logging

def serve_models(monkeypatch, fake_get_models, by_name=None, lists=None, expired=()):
    """Answer the creator lookups from ``fake_get_models``: the subscription
    list read (each one an active subscription) and, unless ``by_name`` answers
    them, the lookups of -u names one by one. ``lists`` maps a list name to its
    members; ``expired`` are the expired subscriptions. The scraper's
    retriever, with its screen, must not run."""
    import ofscraper.data.api.subscriptions.individual as individual
    import ofscraper.data.api.subscriptions.subscriptions as subs
    from ofscraper.data.models.utils import retriver

    async def listed(*_, **kwargs):
        return [m.model for m in await fake_get_models()]

    async def expired_subs(*_, **kwargs):
        return list(expired)

    async def members(names, **kwargs):
        return [u for n in names or () for u in (lists or {}).get(n, [])]

    async def no_retriever(*_, **__):
        pytest.fail("the live watcher must not run the scraper's retriever")

    monkeypatch.setattr(subs, "activeHelper", listed)
    monkeypatch.setattr(subs, "expiredHelper", expired_subs)
    monkeypatch.setattr(individual, "get_subscription", by_name or listed)
    monkeypatch.setattr(live, "_list_members", members)
    monkeypatch.setattr(retriver, "get_models", no_retriever)


def test_without_username_and_filters_it_scans_active_subscriptions(monkeypatch, onlyfans_settings):
    import ofscraper.data.api.subscriptions.subscriptions as subs
    from ofscraper.data.models.utils import retriver

    onlyfans_settings(live=True, usernames=None, excluded_username=None)
    used = []

    async def fake_active(c, strict=False):
        used.append("active_subs")
        yield [
            {"id": 1, "username": "creator_a", "hasStream": True},
            {"id": 2, "username": "creator_b", "hasStream": False},
        ]

    async def fail_retriver():
        pytest.fail("retriver.get_models() must not run when --username is omitted without filters")

    monkeypatch.setattr(subs, "scrape_subscriptions_active", fake_active)
    monkeypatch.setattr(retriver, "get_models", fail_retriver)

    result = asyncio.run(live.get_online_streams(Client(Response(200, {}))))
    assert used == ["active_subs"]
    assert result == [{"accountId": 1, "username": "creator_a"}]


@pytest.mark.parametrize("search_mode", ["individual", None])
def test_with_username_individual_looks_up_by_name_and_checks_session(
    monkeypatch, onlyfans_settings, search_mode
):
    from ofscraper.classes.of.models import Model

    onlyfans_settings(
        live=True,
        usernames=["creator_a"],
        excluded_username=None,
        username_search=search_mode,
    )
    seen_modes = []

    async def fake_get_models():
        seen_modes.append(settings.get_settings().username_search)
        return [
            Model({"id": 1, "username": "creator_a", "hasStream": False}),
            Model({"id": 2, "username": "creator_b", "hasStream": True}),
        ]

    serve_models(monkeypatch, fake_get_models)
    main_client = Client(Response(200, {}))
    checks_client = Client(Response(200, {"isActive": True, "isFinished": False}))

    result = asyncio.run(live.get_online_streams(main_client, checks=checks_client))
    assert seen_modes == [search_mode]
    assert result == [{"accountId": 1, "username": "creator_a"}]
    assert main_client.urls == []
    assert checks_client.urls == [
        "https://onlyfans.com/api2/v2/users/creator_a/streams/active?view=full_with_check"
    ]


def test_with_username_list_search_uses_batch_subscriptions_across_polls(
    monkeypatch, onlyfans_settings
):
    import ofscraper.data.api.subscriptions.subscriptions as subs
    from ofscraper.classes.of.models import Model

    onlyfans_settings(
        live_watch=True,
        usernames=["creator_a"],
        excluded_username=None,
        username_search="list",
    )
    retriver_calls = []
    batch_calls = []

    async def fake_get_models():
        retriver_calls.append(1)
        return [
            Model({"id": 1, "username": "creator_a", "hasStream": False}),
            Model({"id": 2, "username": "creator_b", "hasStream": True}),
        ]

    async def fake_active(c, strict=False):
        batch_calls.append(1)
        yield [
            {"id": 1, "username": "creator_a", "hasStream": True},
            {"id": 2, "username": "creator_b", "hasStream": True},
        ]

    serve_models(monkeypatch, fake_get_models)
    monkeypatch.setattr(subs, "scrape_subscriptions_active", fake_active)
    main_client = Client(Response(200, {}))
    checks_client = Client(Response(200, {}))

    token = live._TARGET_CACHE.set({})
    try:
        # the first poll reads the active list too, so it finds the live creator straight away
        assert asyncio.run(live.get_online_streams(main_client, checks=checks_client)) == [
            {"accountId": 1, "username": "creator_a"}
        ]
        assert asyncio.run(live.get_online_streams(main_client, checks=checks_client)) == [
            {"accountId": 1, "username": "creator_a"}
        ]
    finally:
        live._TARGET_CACHE.reset(token)

    assert len(retriver_calls) == 1
    assert len(batch_calls) == 2
    assert checks_client.urls == []


@pytest.mark.parametrize("search_mode", ["individual", "list"])
def test_a_renamed_creator_is_found_by_the_old_name(monkeypatch, onlyfans_settings, search_mode):
    from ofscraper.classes.of.models import Model

    onlyfans_settings(live=True, usernames=["creator_old"], username_search=search_mode)

    async def fake_get_models():
        return [
            Model({"id": 1, "username": "creator_new", "hasStream": True,
                   "looked_up_as": ["creator_old"]}),
            Model({"id": 2, "username": "creator_b", "hasStream": True}),
        ]

    recorded = []

    async def capture(c, username, **kwargs):
        recorded.append(username)

    serve_models(monkeypatch, fake_get_models)
    install_session(monkeypatch, Client(Response(200, {"isActive": True})))
    monkeypatch.setattr(live_agora, "capture", capture)
    asyncio.run(live.run(False, asyncio.Event()))
    assert recorded == ["creator_new"]


def test_a_skip_flag_counts_as_a_user_filter(monkeypatch, onlyfans_settings):
    import ofscraper.data.api.subscriptions.subscriptions as subs
    from ofscraper.classes.of.models import Model

    # --promo-skip sets promo to False, which is a filter, not "no filter"
    onlyfans_settings(live_watch=True, usernames=None, promo=False)
    resolved = []

    async def fake_get_models():
        resolved.append(1)
        return [Model({"id": 1, "username": "creator_a", "hasStream": True})]

    async def fake_active(c, strict=False):
        yield [{"id": 2, "username": "creator_b", "hasStream": True}]

    serve_models(monkeypatch, fake_get_models)
    monkeypatch.setattr(subs, "scrape_subscriptions_active", fake_active)
    install_session(monkeypatch, Client(Response(200, {})),
                    model_manager=SimpleNamespace(filter_models=lambda models: list(models)))
    token = live._TARGET_CACHE.set({})
    try:
        asyncio.run(live.get_online_streams(Client(Response(200, {}))))
    finally:
        live._TARGET_CACHE.reset(token)
    assert resolved == [1]


def test_the_built_in_list_names_come_from_of_env(monkeypatch, onlyfans_settings):
    from ofscraper.managers.model import ModelManager

    onlyfans_settings(live=True, userlist=["everyone"])
    real_getattr = of_env.getattr
    monkeypatch.setattr(of_env, "getattr",
                        lambda key, default=None: "everyone" if key == "OFSCRAPER_RESERVED_LIST_ALT" else real_getattr(key, default))
    assert not ModelManager.has_active_filters()


def test_renew_off_filters_the_named_creators(monkeypatch, onlyfans_settings):
    from ofscraper.classes.of.models import Model

    onlyfans_settings(live=True, usernames=["creator_a", "creator_b"],
                      username_search="individual", renewal=False)

    async def fake_get_models():
        return [Model({"id": 1, "username": "creator_a", "hasStream": True}),
                Model({"id": 2, "username": "creator_b", "hasStream": True})]

    filtered = []

    def filter_models(models):
        filtered.append([m.name for m in models])
        return [m for m in models if m.name == "creator_a"]

    serve_models(monkeypatch, fake_get_models)
    install_session(monkeypatch, Client(Response(200, {})),
                    model_manager=SimpleNamespace(filter_models=filter_models))
    token = live._TARGET_CACHE.set({})
    try:
        result = asyncio.run(live.get_online_streams(Client(Response(200, {}))))
    finally:
        live._TARGET_CACHE.reset(token)
    assert filtered == [["creator_a", "creator_b"]]
    assert result == [{"accountId": 1, "username": "creator_a"}]


@pytest.mark.parametrize("search_mode", ["individual", "list"])
def test_a_creator_not_found_at_first_is_looked_up_again(
    monkeypatch, onlyfans_settings, caplog, search_mode
):
    import ofscraper.data.api.subscriptions.subscriptions as subs
    from ofscraper.classes.of.models import Model

    onlyfans_settings(live_watch=True, usernames=["creator_a", "creator_b"],
                      username_search=search_mode)

    async def fake_get_models():
        return [Model({"id": 1, "username": "creator_a", "hasStream": False})]

    looked_up = []

    async def fake_individual(accounts=None):
        looked_up.append(list(accounts))
        if len(looked_up) == 1:  # creator_b's lookup failed this time (the lookup logs and goes on)
            return [m.model for m in await fake_get_models()]
        return [{"id": 2, "username": "creator_b", "hasStream": True, "looked_up_as": ["creator_b"]}]

    async def fake_active(c, strict=False):
        yield [{"id": 2, "username": "creator_b", "hasStream": True}]

    serve_models(monkeypatch, fake_get_models, by_name=fake_individual)
    monkeypatch.setattr(subs, "scrape_subscriptions_active", fake_active)
    checks = Client(Response(200, {"isActive": False}))
    token = live._TARGET_CACHE.set({})
    try:
        with caplog.at_level("WARNING", logger="shared"):
            first = asyncio.run(live.get_online_streams(Client(Response(200, {})), checks=checks))
            second = asyncio.run(live.get_online_streams(Client(Response(200, {})), checks=checks))
            third = asyncio.run(live.get_online_streams(Client(Response(200, {})), checks=checks))
    finally:
        live._TARGET_CACHE.reset(token)
    assert first == []
    assert [s["username"] for s in second] == ["creator_b"]
    assert [s["username"] for s in third] == (["creator_b"] if search_mode == "list" else [])
    assert looked_up[1:] == [["creator_b"]]  # once found, it isn't looked up again
    assert caplog.text.count("creator_b") == 1  # one warning while it's missing


def test_list_targets_missing_from_active_subscriptions_are_asked_directly(
    monkeypatch, onlyfans_settings
):
    import ofscraper.data.api.subscriptions.subscriptions as subs
    from ofscraper.classes.of.models import Model

    onlyfans_settings(live_watch=True, usernames=["creator_a", "creator_b"], username_search="list")

    async def fake_get_models():  # creator_a is an expired subscription
        return [Model({"id": 1, "username": "creator_a", "hasStream": False}),
                Model({"id": 2, "username": "creator_b", "hasStream": False})]

    async def fake_active(c, strict=False):
        yield [{"id": 2, "username": "creator_b", "hasStream": False}]

    serve_models(monkeypatch, fake_get_models)
    monkeypatch.setattr(subs, "scrape_subscriptions_active", fake_active)
    checks = Client(Response(200, {"isActive": True}))
    token = live._TARGET_CACHE.set({})
    try:
        asyncio.run(live.get_online_streams(Client(Response(200, {})), checks=checks))
        second = asyncio.run(live.get_online_streams(Client(Response(200, {})), checks=checks))
    finally:
        live._TARGET_CACHE.reset(token)
    assert second == [{"accountId": 1, "username": "creator_a"}]
    assert checks.urls == ["https://onlyfans.com/api2/v2/users/creator_a/streams/active?view=full_with_check"] * 2


def test_many_named_creators_are_checked_from_the_subscription_list(monkeypatch, onlyfans_settings):
    import ofscraper.data.api.subscriptions.subscriptions as subs
    from ofscraper.classes.of.models import Model

    names = ["creator_a", "creator_b", "creator_c"]
    onlyfans_settings(live_watch=True, usernames=names, username_search="individual")

    async def fake_get_models():
        return [Model({"id": i, "username": n, "hasStream": False}) for i, n in enumerate(names, 1)]

    scans = []

    async def fake_active(c, strict=False):
        scans.append(1)
        yield [{"id": 1, "username": "creator_a", "hasStream": False},
               {"id": 2, "username": "creator_b", "hasStream": True},
               {"id": 3, "username": "creator_c", "hasStream": False}]

    real_getattr = of_env.getattr
    monkeypatch.setattr(of_env, "getattr",
                        lambda key, default=None: 2 if key == "LIVE_INDIVIDUAL_MAX" else real_getattr(key, default))
    serve_models(monkeypatch, fake_get_models)
    monkeypatch.setattr(subs, "scrape_subscriptions_active", fake_active)
    checks = Client(Response(200, {"isActive": True}))
    token = live._TARGET_CACHE.set({})
    try:
        result = asyncio.run(live.get_online_streams(Client(Response(200, {})), checks=checks))
    finally:
        live._TARGET_CACHE.reset(token)
    assert result == [{"accountId": 2, "username": "creator_b"}]
    assert scans == [1]
    assert checks.urls == []  # one list scan, not a request per creator


def test_failed_live_checks_warn_once_per_failure_streak(monkeypatch, onlyfans_settings, caplog):
    from ofscraper.classes.of.models import Model

    onlyfans_settings(live_watch=True, usernames=["creator_a"], username_search="individual")

    async def fake_get_models():
        return [Model({"id": 1, "username": "creator_a", "hasStream": False})]

    serve_models(monkeypatch, fake_get_models)
    refused = Client(Response(429))
    token = live._TARGET_CACHE.set({})
    try:
        with caplog.at_level("WARNING", logger="shared"):
            for client in (refused, refused, Client(Response(200, {"isActive": False})), refused):
                asyncio.run(live.get_online_streams(Client(Response(200, {})), checks=client))
    finally:
        live._TARGET_CACHE.reset(token)
    warnings = [r for r in caplog.records if "live check failed" in r.getMessage()]
    assert len(warnings) == 2  # once per streak of failed checks


def _direct_check_run(monkeypatch, onlyfans_settings, active_pages, polls=3, members=None, most=None,
                      expired=False, **values):
    """Poll a few times over 3 creators missing from the active list (expired
    subscriptions with ``expired``); returns the usernames asked directly on
    each poll. ``active_pages`` None: reading the active list fails."""
    import ofscraper.data.api.subscriptions.subscriptions as subs
    from ofscraper.classes.of.models import Model

    onlyfans_settings(live_watch=True, **values)
    creators = [Model({"id": i, "username": f"creator_{i}", "hasStream": False}) for i in (1, 2, 3)]

    async def fake_get_models():
        return [] if expired else creators

    async def fake_active(c, strict=False):
        if active_pages is None:
            raise RuntimeError("active subscriptions: HTTP 500")
        for page in active_pages:
            yield page

    on_list = [{"id": i, "username": f"creator_{i}"} for i in (members or [])]
    serve_models(monkeypatch, fake_get_models, lists={n: on_list for n in values.get("userlist") or []},
                 expired=[m.model for m in creators] if expired else ())
    monkeypatch.setattr(subs, "scrape_subscriptions_active", fake_active)
    if most is not None:
        real_getattr = of_env.getattr
        monkeypatch.setattr(of_env, "getattr",
                            lambda key, default=None: most if key == "LIVE_INDIVIDUAL_MAX" else real_getattr(key, default))
    install_session(monkeypatch, Client(Response(200, {})),
                    model_manager=SimpleNamespace(filter_models=lambda models: list(models)))
    asked = []
    token = live._TARGET_CACHE.set({})
    try:
        for _ in range(polls):
            checks = Client(Response(200, {"isActive": False}))
            try:
                asyncio.run(live.get_online_streams(Client(Response(200, {})), checks=checks))
            except RuntimeError:
                pass  # a failed poll: the watcher warns and polls again later
            asked.append(sorted(u.split("/users/")[1].split("/")[0] for u in checks.urls))
    finally:
        live._TARGET_CACHE.reset(token)
    return asked


OTHER_ACTIVE = [[{"id": 99, "username": "creator_99", "hasStream": False}]]


def test_the_first_list_poll_asks_named_creators_missing_from_active_subscriptions(
    monkeypatch, onlyfans_settings
):
    import ofscraper.data.api.subscriptions.subscriptions as subs
    from ofscraper.classes.of.models import Model

    onlyfans_settings(live=True, usernames=["creator_a"], username_search="list")

    async def fake_get_models():  # an expired subscription; its record has no hasStream
        return [Model({"id": 1, "username": "creator_a"})]

    async def fake_active(c, strict=False):
        yield [{"id": 99, "username": "creator_99", "hasStream": False}]

    serve_models(monkeypatch, fake_get_models)
    monkeypatch.setattr(subs, "scrape_subscriptions_active", fake_active)
    checks = Client(Response(200, {"isActive": True}))
    token = live._TARGET_CACHE.set({})
    try:
        first = asyncio.run(live.get_online_streams(Client(Response(200, {})), checks=checks))
    finally:
        live._TARGET_CACHE.reset(token)
    assert first == [{"accountId": 1, "username": "creator_a"}]


def test_filters_without_names_watch_active_subscriptions_only(monkeypatch, onlyfans_settings, caplog):
    with caplog.at_level("INFO", logger="shared"):
        asked = _direct_check_run(monkeypatch, onlyfans_settings, OTHER_ACTIVE, promo=False)
    assert asked[1:] == [[], []]
    assert caplog.text.count("only active subscriptions are checked") == 1


def test_members_of_a_chosen_user_list_are_asked_directly(monkeypatch, onlyfans_settings):
    asked = _direct_check_run(monkeypatch, onlyfans_settings, OTHER_ACTIVE, members=[1], userlist=["vip"])
    assert asked[1:] == [["creator_1"], ["creator_1"]]


def test_direct_checks_take_turns_above_the_cap(monkeypatch, onlyfans_settings):
    asked = _direct_check_run(monkeypatch, onlyfans_settings, OTHER_ACTIVE, most=2,
                              usernames=["creator_1", "creator_2", "creator_3"], username_search="list")
    assert all(len(a) <= 2 for a in asked)
    assert set(asked[1]) | set(asked[2]) == {"creator_1", "creator_2", "creator_3"}


def test_a_failed_active_scan_asks_nobody_directly(monkeypatch, onlyfans_settings):
    asked = _direct_check_run(monkeypatch, onlyfans_settings, None,
                              usernames=["creator_1", "creator_2", "creator_3"], username_search="list")
    assert asked == [[], [], []]


def test_with_no_active_subscriptions_named_creators_are_still_asked(monkeypatch, onlyfans_settings):
    # an account with only expired subscriptions: the active list is read fine and empty
    asked = _direct_check_run(monkeypatch, onlyfans_settings, [],
                              usernames=["creator_1", "creator_2", "creator_3"], username_search="list")
    assert asked == [["creator_1", "creator_2", "creator_3"]] * 3


def test_with_the_expired_list_expired_subscriptions_are_asked(monkeypatch, onlyfans_settings):
    asked = _direct_check_run(monkeypatch, onlyfans_settings, [], expired=True, userlist=["expired"])
    assert asked == [["creator_1", "creator_2", "creator_3"]] * 3


def test_the_active_list_is_read_strictly(monkeypatch):
    import ofscraper.data.api.subscriptions.subscriptions as subs

    async def scan(strict):
        return [page async for page in subs.scrape_subscriptions_active(Client(Response(500)), strict=strict)]

    assert asyncio.run(scan(False)) == []  # the scraper's read ends quietly
    with pytest.raises(Exception):
        asyncio.run(scan(True))


def test_a_partial_subscription_lookup_is_retried(monkeypatch, onlyfans_settings):
    onlyfans_settings(live_watch=True, usernames=["ALL"], userlist=["active"],
                      blacklist=[], renewal=True)
    first = Response(200, {"list": [{"id": 1, "username": "first"}], "hasMore": True})
    last = Response(200, {"list": [{"id": 2, "username": "second", "hasStream": True}]})
    client = PagedClient(first, Response(500), first, last, first, last)
    install_session(monkeypatch, client,
                    model_manager=SimpleNamespace(filter_models=list))

    async def check():
        token = live._TARGET_CACHE.set({})
        try:
            with pytest.raises(RuntimeError, match="HTTP 500"):
                await live.get_online_streams(client)
            assert await live.get_online_streams(client) == [{"accountId": 2, "username": "second"}]
        finally:
            live._TARGET_CACHE.reset(token)

    asyncio.run(check())


@pytest.mark.parametrize("member_lookup_fails", [False, True])
def test_a_failed_blacklist_lookup_is_retried(monkeypatch, onlyfans_settings, member_lookup_fails):
    import ofscraper.data.api.subscriptions.individual as individual

    onlyfans_settings(live_watch=True, usernames=["first", "second"],
                      username_search="individual", blacklist=["blocked"])
    creators = [{"id": i, "username": name, "hasStream": True}
                for i, name in [(1, "first"), (2, "second")]]

    async def profiles(_):
        return creators

    lists = Response(200, {"list": [{"id": 7, "name": "blocked"}]})
    members = Response(200, {"list": [creators[0]]})
    failure = Response(500, error=asyncio.TimeoutError())
    failed_scan = [lists, failure] if member_lookup_fails else [failure]
    client = PagedClient(*failed_scan, lists, members)
    monkeypatch.setattr(individual, "get_subscription", profiles)
    install_session(monkeypatch, client,
                    model_manager=SimpleNamespace(filter_models=list))

    async def check():
        token = live._TARGET_CACHE.set({})
        try:
            with pytest.raises((RuntimeError, asyncio.TimeoutError)):
                await live.get_online_streams(client)
            assert await live.get_online_streams(client) == [{"accountId": 2, "username": "second"}]
        finally:
            live._TARGET_CACHE.reset(token)

    asyncio.run(check())


def test_a_named_creator_on_a_black_list_is_left_out_not_looked_up_again(
    monkeypatch, onlyfans_settings, caplog
):
    import ofscraper.data.api.subscriptions.subscriptions as subs
    from ofscraper.classes.of.models import Model

    onlyfans_settings(live_watch=True, usernames=["creator_a", "creator_b"],
                      username_search="list", blacklist=["blocked"])

    async def fake_get_models():
        return [Model({"id": 1, "username": "creator_a", "hasStream": False}),
                Model({"id": 2, "username": "creator_b", "hasStream": True})]

    looked_up = []

    async def fake_individual(accounts=None):
        looked_up.append(list(accounts))
        return [{"id": 2, "username": "creator_b", "hasStream": True, "looked_up_as": ["creator_b"]}]

    async def fake_active(c, strict=False):
        yield [{"id": 1, "username": "creator_a", "hasStream": False},
               {"id": 2, "username": "creator_b", "hasStream": True}]

    serve_models(monkeypatch, fake_get_models, by_name=fake_individual,
                 lists={"blocked": [{"id": 2, "username": "creator_b"}]})
    monkeypatch.setattr(subs, "scrape_subscriptions_active", fake_active)
    install_session(monkeypatch, Client(Response(200, {})),
                    model_manager=SimpleNamespace(filter_models=lambda models: list(models)))
    token = live._TARGET_CACHE.set({})
    try:
        with caplog.at_level("WARNING", logger="shared"):
            results = [asyncio.run(live.get_online_streams(Client(Response(200, {})),
                                                           checks=Client(Response(200, {}))))
                       for _ in range(3)]
    finally:
        live._TARGET_CACHE.reset(token)
    assert results == [[], [], []]
    assert looked_up == []
    assert "Could not look up" not in caplog.text


@pytest.mark.parametrize("blacklist", [
    "ofscraper.active", "active", "ofscraper.expired", "expired", "ofscraper.main", "main",
])
def test_individual_targets_respect_builtin_blacklists(monkeypatch, onlyfans_settings, blacklist):
    import ofscraper.data.api.subscriptions.individual as individual

    onlyfans_settings(live_watch=True, usernames=["creator_a", "creator_b"],
                      username_search="individual", blacklist=[blacklist])
    creators = [{"id": i, "username": name, "hasStream": True}
                for i, name in [(1, "creator_a"), (2, "creator_b")]]

    async def profiles(_):
        return creators

    class BlacklistClient(Client):
        @contextlib.asynccontextmanager
        async def requests_async(self, url=None, **kwargs):
            self.urls.append(url)
            subscription_urls = [of_env.getattr(key).format(0) for key in
                                 ("subscriptionsActiveEP", "subscriptionsExpiredEP")]
            yield Response(200, {"list": creators[:1] if url in subscription_urls else []})

    client = BlacklistClient(None)
    monkeypatch.setattr(individual, "get_subscription", profiles)
    install_session(monkeypatch, client, model_manager=SimpleNamespace(filter_models=list))

    async def check():
        token = live._TARGET_CACHE.set({})
        try:
            for _ in range(2):
                assert await live.get_online_streams(
                    client, checks=Client(Response(200, {"isActive": True}))
                ) == [{"accountId": 2, "username": "creator_b"}]
        finally:
            live._TARGET_CACHE.reset(token)

    asyncio.run(check())


def test_a_name_that_keeps_missing_is_looked_up_less_often(monkeypatch, onlyfans_settings, caplog):
    from ofscraper.classes.of.models import Model

    onlyfans_settings(live_watch=True, usernames=["creator_a", "no_such_name"], username_search="individual")

    async def fake_get_models():
        return [Model({"id": 1, "username": "creator_a", "hasStream": False})]

    looked_up = []

    async def fake_individual(accounts=None):
        looked_up.append(list(accounts))
        return [m.model for m in await fake_get_models() if m.name in accounts]

    serve_models(monkeypatch, fake_get_models, by_name=fake_individual)
    token = live._TARGET_CACHE.set({})
    try:
        with caplog.at_level("WARNING", logger="shared"):
            for _ in range(25):
                asyncio.run(live.get_online_streams(Client(Response(200, {})),
                                                    checks=Client(Response(200, {"isActive": False}))))
    finally:
        live._TARGET_CACHE.reset(token)
    # three misses in a row (the first lookup and two more), then every 10th poll
    assert looked_up[0] == ["creator_a", "no_such_name"]
    assert len(looked_up[1:]) == 4
    assert caplog.text.count("every 10th check") == 1


@pytest.mark.parametrize("watch", [True, False])
def test_a_missed_lookup_promises_a_retry_only_when_watching(monkeypatch, onlyfans_settings, caplog, watch):
    onlyfans_settings(live=not watch, live_watch=watch, usernames=["no_such_name"], username_search="individual")

    async def nobody():
        return []

    serve_models(monkeypatch, nobody)
    token = live._TARGET_CACHE.set({})
    try:
        with caplog.at_level("WARNING", logger="shared"):
            asyncio.run(live.get_online_streams(Client(Response(200, {}))))
    finally:
        live._TARGET_CACHE.reset(token)
    assert "Could not look up no_such_name" in caplog.text
    assert ("next check" in caplog.text) == watch


def test_a_lookup_that_raised_is_tried_again_next_poll(monkeypatch, onlyfans_settings):
    from ofscraper.classes.of.models import Model

    onlyfans_settings(live_watch=True, usernames=["creator_a"], username_search="individual")
    calls = []

    async def fake_get_models():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("lookup failed")
        return [Model({"id": 1, "username": "creator_a", "hasStream": True})]

    serve_models(monkeypatch, fake_get_models)
    checks = Client(Response(200, {"isActive": True}))
    token = live._TARGET_CACHE.set({})
    try:
        with pytest.raises(RuntimeError):
            asyncio.run(live.get_online_streams(Client(Response(200, {})), checks=checks))
        second = asyncio.run(live.get_online_streams(Client(Response(200, {})), checks=checks))
    finally:
        live._TARGET_CACHE.reset(token)
    assert second == [{"accountId": 1, "username": "creator_a"}]
    assert len(calls) == 2


def test_all_with_filters_looks_up_again_when_nothing_came_back(monkeypatch, onlyfans_settings):
    import ofscraper.data.api.subscriptions.subscriptions as subs
    from ofscraper.classes.of.models import Model

    onlyfans_settings(live_watch=True, usernames=None, promo=False)
    answers = [[], [Model({"id": 1, "username": "creator_a", "hasStream": True})]]
    calls = []

    async def fake_get_models():
        calls.append(1)
        return answers[len(calls) - 1]

    async def fake_active(c, strict=False):
        yield []

    serve_models(monkeypatch, fake_get_models)
    monkeypatch.setattr(subs, "scrape_subscriptions_active", fake_active)
    install_session(monkeypatch, Client(Response(200, {})),
                    model_manager=SimpleNamespace(filter_models=lambda models: list(models)))
    token = live._TARGET_CACHE.set({})
    try:
        first = asyncio.run(live.get_online_streams(Client(Response(200, {}))))
        second = asyncio.run(live.get_online_streams(Client(Response(200, {}))))
    finally:
        live._TARGET_CACHE.reset(token)
    assert first == []
    assert second == [{"accountId": 1, "username": "creator_a"}]
    assert len(calls) == 2


def test_all_with_filters_finding_nobody_is_looked_up_less_often(monkeypatch, onlyfans_settings, caplog):
    onlyfans_settings(live_watch=True, usernames=None, promo=False)
    calls = []

    async def fake_get_models():
        calls.append(1)
        return []

    serve_models(monkeypatch, fake_get_models)
    install_session(monkeypatch, Client(Response(200, {})),
                    model_manager=SimpleNamespace(filter_models=lambda models: list(models)))
    token = live._TARGET_CACHE.set({})
    try:
        with caplog.at_level("WARNING", logger="shared"):
            for _ in range(25):
                asyncio.run(live.get_online_streams(Client(Response(200, {}))))
    finally:
        live._TARGET_CACHE.reset(token)
    assert len(calls) == 5  # polls 1 to 3, then every 10th poll
    assert caplog.text.count("every 10th check") == 1


def test_target_creators_are_resolved_once_across_watch_polls(monkeypatch, onlyfans_settings):
    from ofscraper.classes.of.models import Model

    onlyfans_settings(
        live_watch=True,
        usernames=["creator_a"],
        excluded_username=None,
        username_search="individual",
    )
    retriver_calls = []

    async def fake_get_models():
        retriver_calls.append(1)
        return [Model({"id": 1, "username": "creator_a", "hasStream": False})]

    serve_models(monkeypatch, fake_get_models)
    main_client = Client(Response(200, {}))
    checks_client = Client(Response(200, {"isActive": False}))

    token = live._TARGET_CACHE.set({})
    try:
        assert asyncio.run(live.get_online_streams(main_client, checks=checks_client)) == []
        assert asyncio.run(live.get_online_streams(main_client, checks=checks_client)) == []
        assert asyncio.run(live.get_online_streams(main_client, checks=checks_client)) == []
    finally:
        live._TARGET_CACHE.reset(token)

    assert len(retriver_calls) == 1
    assert main_client.urls == []
    assert len(checks_client.urls) == 3


def test_all_with_user_filters_caches_targets_and_uses_batch_subscriptions(
    monkeypatch, onlyfans_settings
):
    import ofscraper.data.api.subscriptions.subscriptions as subs
    from ofscraper.classes.of.models import Model
    from ofscraper.managers.model import ModelManager

    onlyfans_settings(live_watch=True, usernames=None, excluded_username=[], userlist=["vip"])
    retriver_calls = []
    batch_calls = []

    async def fake_get_models():
        retriver_calls.append(1)
        return [
            Model({"id": 1, "username": "creator_a", "hasStream": False}),
            Model({"id": 2, "username": "creator_b", "hasStream": False}),
        ]

    def fake_filter_models(self, models):
        return [m for m in models if m.id == 1]

    async def fake_active(c, strict=False):
        batch_calls.append(1)
        yield [
            {"id": 1, "username": "creator_a", "hasStream": True},
            {"id": 2, "username": "creator_b", "hasStream": True},
        ]

    serve_models(monkeypatch, fake_get_models)
    monkeypatch.setattr(ModelManager, "filter_models", fake_filter_models)
    monkeypatch.setattr(subs, "scrape_subscriptions_active", fake_active)
    main_client = Client(Response(200, {}))
    checks_client = Client(Response(200, {}))

    token = live._TARGET_CACHE.set({})
    try:
        for _ in range(3):  # the first poll reads the active list too
            assert asyncio.run(live.get_online_streams(main_client, checks=checks_client)) == [
                {"accountId": 1, "username": "creator_a"}
            ]
    finally:
        live._TARGET_CACHE.reset(token)

    assert len(retriver_calls) == 1
    assert len(batch_calls) == 3
    assert checks_client.urls == []


def test_concurrent_individual_checks_respect_env_concurrency_and_stream_url(
    monkeypatch, onlyfans_settings
):
    from ofscraper.classes.of.models import Model

    monkeypatch.setenv("OFSC_LIVE_CHECK_CONCURRENCY", "2")
    monkeypatch.setenv("OFSC_STREAM_ACTIVE_URL", "https://example.invalid/custom/{}/live")
    of_env.get_all_configs(forced=True)

    try:
        onlyfans_settings(
            live=True,
            usernames=["u1", "u2", "u3", "u4"],
            username_search="individual",
        )

        async def fake_get_models():
            return [
                Model({"id": idx, "username": f"u{idx}", "hasStream": False})
                for idx in range(1, 5)
            ]

        serve_models(monkeypatch, fake_get_models)

        in_flight = 0
        max_seen = 0
        seen_urls = []

        class TrackingClient:
            @contextlib.asynccontextmanager
            async def requests_async(self, url=None, **kwargs):
                nonlocal in_flight, max_seen
                seen_urls.append(url)
                in_flight += 1
                max_seen = max(max_seen, in_flight)
                try:
                    await asyncio.sleep(0.02)
                    yield Response(200, {"isActive": url.endswith("/u2/live")})
                finally:
                    in_flight -= 1

        result = asyncio.run(
            live.get_online_streams(Client(Response(200, {})), checks=TrackingClient())
        )
        assert result == [{"accountId": 2, "username": "u2"}]
        assert max_seen == 2
        assert sorted(seen_urls) == [
            f"https://example.invalid/custom/u{idx}/live" for idx in range(1, 5)
        ]
    finally:
        monkeypatch.delenv("OFSC_LIVE_CHECK_CONCURRENCY", raising=False)
        monkeypatch.delenv("OFSC_STREAM_ACTIVE_URL", raising=False)
        of_env.get_all_configs(forced=True)


def test_a_recording_is_announced_only_when_something_was_captured(monkeypatch, onlyfans_settings, caplog):
    onlyfans_settings(live=True)
    install_session(monkeypatch, Client(Response(404)))

    async def online(c, checks=None):
        return [{"accountId": 1, "username": "creator_a"}, {"accountId": 2, "username": "creator_b"}]

    async def capture(c, username, out, **kwargs):
        # creator_b's stream ended before anything came
        return [out] if username == "creator_a" else None

    monkeypatch.setattr(live, "get_online_streams", online)
    monkeypatch.setattr(live_agora, "capture", capture)
    with caplog.at_level("DEBUG", logger="shared"):
        asyncio.run(live.run(False, asyncio.Event()))
    info = [r.getMessage() for r in caplog.records if r.levelname == "INFO" and "OnlyFans livestream" in r.getMessage()]
    assert any("creator_a" in m for m in info)
    assert not any("creator_b" in m for m in info)


def test_idle_and_live_status_logs_announce_transitions_once(monkeypatch, onlyfans_settings, caplog):
    onlyfans_settings(live_watch=True, live_interval=10, usernames=["creator_a"])
    install_session(monkeypatch, Client(Response(404)))

    polls = iter([
        [],
        [],
        [{"accountId": 1, "username": "creator_a"}],
        [{"accountId": 1, "username": "creator_a"}],
        [],
        [],
    ])
    stop = asyncio.Event()
    recording_started = threading.Event()
    finish_recording = threading.Event()

    async def fake_online(c, checks=None):
        try:
            return next(polls)
        except StopIteration:
            stop.set()
            return []

    async def fake_capture(c, out, **kwargs):
        recording_started.set()
        await asyncio.to_thread(finish_recording.wait, 5)
        return [out]

    monkeypatch.setattr(live, "get_online_streams", fake_online)
    monkeypatch.setattr(live_agora, "capture", fake_capture)

    class FastWatcher(shared.LiveWatcher):
        def __init__(self, fetch_online, record, **kwargs):
            super().__init__(
                fetch_online,
                record,
                max_concurrent=kwargs.get("max_concurrent", 2),
                interval=0.01,
                jitter=0,
                once=kwargs.get("once", False),
            )

    monkeypatch.setattr(shared, "LiveWatcher", FastWatcher)

    async def run_watch():
        task = asyncio.ensure_future(live.run(True, stop))
        await asyncio.to_thread(recording_started.wait, 5)
        await asyncio.sleep(0.05)
        finish_recording.set()
        await asyncio.wait_for(task, 5)

    with caplog.at_level("INFO", logger="shared"):
        asyncio.run(run_watch())

    info_messages = [r.getMessage() for r in caplog.records if r.levelname == "INFO"]
    idle_logs = [m for m in info_messages if "No active OnlyFans livestreams" in m]
    live_logs = [m for m in info_messages if "Live now (1): creator_a" in m]

    # Once before stream starts, once after stream ends (not repeated on consecutive empty polls)
    assert len(idle_logs) == 2
    # Once when creator_a goes live (not repeated while still recording)
    assert len(live_logs) == 1


def test_live_now_does_not_repeat_when_queued_or_capture_missing(
    monkeypatch, onlyfans_settings, caplog
):
    onlyfans_settings(live_watch=True, live_interval=10, live_max=1)
    install_session(monkeypatch, Client(Response(404)))

    streams = [
        {"accountId": 1, "username": "creator_a"},
        {"accountId": 2, "username": "creator_b"},
    ]
    polls = iter([streams, streams, streams])
    stop = asyncio.Event()
    started = threading.Event()
    finish = threading.Event()

    async def fake_online(c, checks=None):
        try:
            return next(polls)
        except StopIteration:
            stop.set()
            return []

    async def fake_capture(c, out, **kwargs):
        started.set()
        await asyncio.to_thread(finish.wait, 5)
        return [out]

    monkeypatch.setattr(live, "get_online_streams", fake_online)
    monkeypatch.setattr(live_agora, "capture", fake_capture)

    class FastWatcher(shared.LiveWatcher):
        def __init__(self, fetch_online, record, **kwargs):
            super().__init__(
                fetch_online,
                record,
                max_concurrent=kwargs.get("max_concurrent", 2),
                interval=0.01,
                jitter=0,
                once=kwargs.get("once", False),
            )

    monkeypatch.setattr(shared, "LiveWatcher", FastWatcher)

    async def run_watch():
        task = asyncio.ensure_future(live.run(True, stop))
        await asyncio.to_thread(started.wait, 5)
        await asyncio.sleep(0.05)
        finish.set()
        await asyncio.wait_for(task, 5)

    with caplog.at_level("INFO", logger="shared"):
        asyncio.run(run_watch())

    live_logs = [
        r.getMessage()
        for r in caplog.records
        if r.levelname == "INFO" and r.getMessage().startswith("Live now")
    ]
    # creator_b waited in queue because live_max=1, yet "Live now" logged only once
    assert live_logs == ["Live now (2): creator_a, creator_b"]


def test_failed_polls_warn_once_per_failure_streak(monkeypatch, onlyfans_settings, caplog):
    onlyfans_settings(live_watch=True, live_interval=10)
    install_session(monkeypatch, Client(Response(404)))

    outcomes = iter([
        RuntimeError("network down"),
        RuntimeError("network down"),
        [],
        RuntimeError("network down again"),
    ])
    stop = asyncio.Event()

    async def fake_online(c, checks=None):
        try:
            item = next(outcomes)
        except StopIteration:
            stop.set()
            return []
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(live, "get_online_streams", fake_online)

    class FastWatcher(shared.LiveWatcher):
        def __init__(self, fetch_online, record, **kwargs):
            super().__init__(
                fetch_online,
                record,
                max_concurrent=kwargs.get("max_concurrent", 2),
                interval=0.01,
                jitter=0,
                once=kwargs.get("once", False),
            )

    monkeypatch.setattr(shared, "LiveWatcher", FastWatcher)

    with caplog.at_level("WARNING", logger="shared"):
        asyncio.run(asyncio.wait_for(live.run(True, stop), timeout=5))

    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.levelname == "WARNING" and "OnlyFans livestream check failed:" in r.getMessage()
    ]
    assert warnings == [
        "OnlyFans livestream check failed: network down",
        "OnlyFans livestream check failed: network down again",
    ]




def test_live_options_and_type_options_override_onlyfans_path(monkeypatch, tmp_path):
    import ofscraper.utils.config.file as config_file

    when = datetime.datetime(2026, 11, 23, 8, 5, 9, tzinfo=datetime.timezone.utc)
    cfg = {
        "live_options": {
            "save_location": str(tmp_path / "live_root"),
            "dir_format": "{sitename}/streams/{model_username}",
            "file_format": "rec_{model_username}_{date}",
        },
        "type_options": {},
    }
    monkeypatch.setattr(config_file, "open_config", lambda: cfg)
    assert live.recording_path(tmp_path, "creator_a", when) == (
        tmp_path / "live_root" / "OnlyFans" / "streams" / "creator_a" / "rec_creator_a_20261123_080509.mkv"
    )

    cfg["type_options"] = {
        "livestreams": {
            "save_location": str(tmp_path / "type_live"),
            "dir_format": "{model_username}/VODs",
        }
    }
    assert live.recording_path(tmp_path, "creator_a", when) == (
        tmp_path / "type_live" / "creator_a" / "VODs" / "rec_creator_a_20261123_080509.mkv"
    )


def test_onlyfans_lookup_misses_show_as_backoff_rows(monkeypatch, onlyfans_settings):
    import ofscraper.utils.events as of_events
    from ofscraper.classes.of.models import Model

    onlyfans_settings(live_watch=True, usernames=["creator_a", "ghost"], username_search="individual")

    async def fake_get_models():
        return [Model({"id": 1, "username": "creator_a", "hasStream": False})]

    async def fake_individual(accounts=None):
        return [m.model for m in await fake_get_models()]

    serve_models(monkeypatch, fake_get_models, by_name=fake_individual)
    backoffs = []

    def on_poll(state=None, site=None, **kw):
        if state == "backoff":
            backoffs.append((site, kw))

    of_events.subscribe("live_poll", on_poll)
    checks = Client(Response(200, {"isActive": False}))
    token = live._TARGET_CACHE.set({})
    try:
        for _ in range(3):
            asyncio.run(live.get_online_streams(Client(Response(200, {})), checks=checks))
    finally:
        live._TARGET_CACHE.reset(token)
        of_events.unsubscribe("live_poll", on_poll)

    assert backoffs and all(site == "onlyfans" for site, _ in backoffs)
    last = backoffs[-1][1]["lookup_backoffs"]
    assert [(b["name"], b["misses"], b["backed_off"]) for b in last] == [("ghost", 3, True)]


def _backoff_polls(monkeypatch, onlyfans_settings, polls, between=None):
    """Poll ``polls`` times for creator_a and a name OnlyFans doesn't have;
    ``between(poll)`` runs before each poll. Returns the names looked up by
    name on each poll and the backoff events."""
    import ofscraper.utils.events as of_events
    from ofscraper.classes.of.models import Model

    onlyfans_settings(live_watch=True, usernames=["creator_a", "ghost"], username_search="individual")
    looked_up = []

    async def fake_get_models():
        return [Model({"id": 1, "username": "creator_a", "hasStream": False})]

    async def fake_individual(accounts=None):
        looked_up[-1].extend(sorted(accounts or ()))
        return [m.model for m in await fake_get_models()]

    serve_models(monkeypatch, fake_get_models, by_name=fake_individual)
    backoffs = []

    def on_poll(state=None, site=None, **kw):
        if state == "backoff":
            backoffs.append(kw)

    of_events.subscribe("live_poll", on_poll)
    checks = Client(Response(200, {"isActive": False}))
    token = live._TARGET_CACHE.set({})
    try:
        for poll in range(1, polls + 1):
            if between:
                between(poll)
            looked_up.append([])
            asyncio.run(live.get_online_streams(Client(Response(200, {})), checks=checks))
    finally:
        live._TARGET_CACHE.reset(token)
        of_events.unsubscribe("live_poll", on_poll)
    return looked_up, backoffs


def test_a_backed_off_name_added_again_is_looked_up_on_the_next_poll(monkeypatch, onlyfans_settings):
    readded = set()
    watcher = SimpleNamespace(take_readded=lambda: {readded.pop()} if readded else set())

    def between(poll):
        if poll == 5:
            readded.add("ghost")

    token = live._WATCHER.set(watcher)
    try:
        looked_up, _ = _backoff_polls(monkeypatch, onlyfans_settings, 5, between)
    finally:
        live._WATCHER.reset(token)

    # backed off from the 3rd miss: poll 4 leaves it out, + Add User on poll 5 doesn't
    assert "ghost" not in looked_up[3]
    assert "ghost" in looked_up[4]


def test_without_a_name_looked_up_the_backoff_rows_are_cleared(monkeypatch, onlyfans_settings):
    import ofscraper.data.api.subscriptions.subscriptions as subs

    async def no_live(c, strict=False):
        yield [{"id": 1, "username": "creator_a", "hasStream": False}]

    def between(poll):
        if poll == 4:
            # every subscription instead of the -u names: none is looked up
            settings.get_settings().usernames = None
            monkeypatch.setattr(subs, "scrape_subscriptions_active", no_live)

    _, backoffs = _backoff_polls(monkeypatch, onlyfans_settings, 4, between)

    assert backoffs[-1]["lookup_backoffs"] == []
    assert backoffs[-1]["cleared_lookups"] == ["ghost"]


@pytest.mark.parametrize("watch, started", [(True, True), (False, False)])
def test_mark_read_runs_only_while_watching_and_stops_with_it(monkeypatch, onlyfans_settings, watch, started):
    onlyfans_settings(live=not watch, live_watch=watch, mark_read=["creator_a"])
    install_session(monkeypatch, Client(Response(200, {})))
    seen = []

    async def fake(c, names, messages):
        seen.append(names.names())
        try:
            await asyncio.sleep(60)
        finally:
            seen.append("stopped")

    async def watching(self, stop=None):
        await asyncio.sleep(0.01)

    monkeypatch.setattr(live.mark_read, "run", fake)
    monkeypatch.setattr(shared.LiveWatcher, "run", watching)
    asyncio.run(live.run(watch))
    assert seen == ([["creator_a"], "stopped"] if started else [])


def test_live_exclusions_need_every_list_and_compare_ids_as_text(monkeypatch, onlyfans_settings):
    onlyfans_settings(live=True, usernames=None, excluded_username=None, blacklist=["omit"])
    asked = []

    async def members(names, **kwargs):
        asked.append(kwargs)
        return [{"id": "1"}]

    monkeypatch.setattr(live, "_list_members", members)
    models = [SimpleNamespace(id=1, name="a", model={}), SimpleNamespace(id=2, name="b", model={})]
    targets, _, _ = asyncio.run(live._resolve_target_creators(None, None, True, False, models, {}))
    assert [t["accountId"] for t in targets] == [2]
    assert asked == [{"require_all": True}]


@pytest.mark.parametrize("watch", [True, False])
def test_watching_listens_for_onlyfans_own_alert(onlyfans_settings, monkeypatch, watch):
    """A push checks who is live at once; --live only checks the one time."""
    onlyfans_settings(live_watch=watch, live=not watch, live_interval=3600)
    install_session(monkeypatch, Client(Response(404)))
    polls, listening = [], []

    async def online(c, checks=None):
        polls.append(1)
        if len(polls) == 2:
            stop.set()
        return []

    async def listen(c, path, on_push):
        listening.append(path.name)
        while not polls:
            await asyncio.sleep(0.01)
        on_push({"title": "live"})
        try:
            await asyncio.Event().wait()
        finally:
            listening.append("closed")

    monkeypatch.setattr(live, "get_online_streams", online)
    monkeypatch.setattr(live.live_push, "listen", listen)

    async def main():
        nonlocal stop
        stop = asyncio.Event()
        await asyncio.wait_for(live.run(watch, stop), timeout=10)

    stop = None
    asyncio.run(main())
    assert len(polls) == (2 if watch else 1)
    assert listening == ([live.PUSH_FILE, "closed"] if watch else [])


def test_messages_arent_collected_when_nobody_can_be_marked_read(monkeypatch, onlyfans_settings):
    """Should the marking end, nothing takes them, so they'd pile up for as long as it runs."""
    onlyfans_settings(live_watch=True, live=False, mark_read=["gone"])
    install_session(monkeypatch, Client(Response(200, {})))
    kept = {}

    async def nobody(c, names, messages):
        return None

    async def listen(c, handlers, *args):
        kept["handlers"] = handlers
        await asyncio.sleep(60)

    async def watching(self, stop=None):
        await asyncio.sleep(0.05)

    monkeypatch.setattr(live.mark_read, "run", nobody)
    monkeypatch.setattr(live.site_socket, "listen", listen)
    monkeypatch.setattr(shared.LiveWatcher, "run", watching)
    asyncio.run(live.run(True))
    # --download-new's own handler stays
    assert [taker.__name__ for taker in kept["handlers"][live.mark_read.EVENT]] == ["on_message"]


def test_onlyfans_watch_passes_clock_skew_margin_to_download_new(monkeypatch, onlyfans_settings):
    import arrow

    onlyfans_settings(
        live_watch=True,
        live=False,
        watch_areas=["posts", "live"],
        download_new=["creator_a"],
    )
    install_session(monkeypatch, Client(Response(200, {})))
    fixed_now = arrow.get("2026-05-01T12:00:00+00:00")
    monkeypatch.setattr(live.download_new.arrow, "utcnow", lambda: fixed_now)
    captured = {}

    async def fake_download_new(c, wanted, handlers, *, areas=None, mediatypes=(), since=None):
        captured["since"] = since
        captured["areas"] = areas

    async def watching(self, stop=None):
        await asyncio.sleep(0)

    monkeypatch.setattr(live.download_new, "run", fake_download_new)
    monkeypatch.setattr(shared.LiveWatcher, "run", watching)
    asyncio.run(live.run(True))
    assert captured["since"] == "2026-05-01 11:55:00"
    assert captured["areas"] == ("posts",)
