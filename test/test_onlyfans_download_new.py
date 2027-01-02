"""--download-new: chosen creators' posts and messages are downloaded as they arrive."""

import asyncio
import contextlib
import os
import sys
from types import SimpleNamespace

import arrow
import cloup
import pytest
from click.testing import CliRunner

import ofscraper.main.open.load  # noqa: F401
import ofscraper.utils.live.turns as turns
from ofscraper.sites.onlyfans import download_new, site_socket
from ofscraper.utils.args.parse.arguments import automatic
from ofscraper.utils.args.parse.group_bundles.main import check_live_watch_options

WANTED, OTHER = 101, 202


class Response:
    def __init__(self, status, data=None):
        self.status = status
        self.data = data

    async def json_(self):
        return self.data


class OnlyFans:
    """Gives each lookup its next reply; the last one repeats."""

    def __init__(self, **replies):
        self.replies = replies
        self.asked = []

    @contextlib.asynccontextmanager
    async def requests_async(self, url=None, **_):
        if "/users/" in url and "/posts?" not in url:
            uid = {"wanted": WANTED}.get(url.rsplit("/", 1)[1])
            yield Response(200, {"id": uid}) if uid else Response(404)
            return
        self.asked.append(url)
        replies = self.replies["message" if "/chats/" in url else "newest" if "/users/" in url else "post"]
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if isinstance(reply, Exception):
            raise reply
        yield reply if isinstance(reply, Response) else Response(200, reply)


def media(*openable):
    return [{"id": n, "canView": can} for n, can in enumerate(openable, 1)]


def post(*openable, author=WANTED, age=5, **more):
    return {"id": 7, "author": {"id": author}, "media": media(*openable),
            "postedAt": arrow.utcnow().shift(seconds=-age).isoformat(), **more}


def message(*openable, uid=WANTED, **more):
    return {"id": 9, "fromUser": {"id": uid}, "media": media(*openable), **more}


@pytest.fixture(autouse=True)
def quick(monkeypatch, tmp_path_factory):
    config = tmp_path_factory.mktemp("config") / "config.json"
    config.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(download_new.common_paths, "get_config_path", lambda: config)
    monkeypatch.setattr(download_new, "READY_WAITS", (0, 0, 0))
    monkeypatch.setattr(download_new, "LOOKUP_WAITS", (0, 0))
    monkeypatch.setattr(download_new, "scan_command", lambda name, areas, ids=(), everything=False, after=None: (
        name, sorted(areas), "all" if everything else after or sorted(ids)))


def scans(site, *events, code=0, since=None):
    """The scans made for these socket messages, ``(name, areas, post ids)`` each."""
    made = []

    async def scan(command):
        made.append(command)
        return code

    async def go():
        arrivals = download_new.Arrivals(site, {str(WANTED): "wanted"}, scan, since=since)
        handlers = {download_new.POST_EVENT: [arrivals.on_post], download_new.MESSAGE_EVENT: [arrivals.on_message]}
        worker = asyncio.create_task(arrivals.scans())
        for event in events:
            site_socket.dispatch(event, handlers)
            async with asyncio.timeout(10):
                while arrivals.tasks or arrivals.jobs or arrivals.work.is_set():
                    await asyncio.sleep(0.01)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await arrivals.close()

    asyncio.run(go())
    return made


def event(key, value):
    import json

    return json.dumps({key: value})


POSTED = event("post_updated", "7")


def test_a_new_post_starts_a_short_scan_and_the_same_one_again_doesnt():
    site = OnlyFans(post=[post(True)])
    assert scans(site, POSTED, POSTED) == [("wanted", ["timeline"], [])]


def test_a_post_that_opens_up_later_is_downloaded_then():
    assert scans(OnlyFans(post=[post(False), post(False, True)]), POSTED, POSTED) == [("wanted", ["timeline"], [])]


def test_an_older_post_that_opens_up_is_downloaded_by_its_id_after_the_ordinary_scan():
    site = OnlyFans(post=[post(True, age=86400)])
    assert scans(site, POSTED) == [("wanted", ["timeline"], []), ("wanted", ["timeline"], ["7"])]


def test_the_older_post_waits_when_the_ordinary_scan_wasnt_complete(caplog):
    """Its id alone would make later scans start at that post."""
    site = OnlyFans(post=[post(True, age=86400)])
    assert scans(site, POSTED, code=4) == [("wanted", ["timeline"], [])]
    assert "status 4" in caplog.text


def test_watch_scans_only_from_its_start():
    """An ordinary scan of a creator who was never downloaded gets all they ever posted."""
    assert scans(OnlyFans(post=[post(True)]), POSTED, since="start") == [("wanted", ["timeline"], "start")]
    assert scans(OnlyFans(), event("api2_chat_message", message(True)), since="start") == [
        ("wanted", ["messages"], "start")]


@pytest.mark.parametrize("code", [0, 4])
def test_watch_gets_an_older_post_that_opens_up_by_its_id_before_the_dated_scan(code):
    """The dated scan makes the next ordinary run a full one, and a scan by id would undo that."""
    site = OnlyFans(post=[post(True, age=86400)])
    assert scans(site, POSTED, code=code, since="start") == [
        ("wanted", ["timeline"], ["7"]), ("wanted", ["timeline"], "start")]


def test_watch_doesnt_scan_everything_when_many_posts_open_up():
    made = []

    async def scan(command):
        made.append(command)
        return 0

    async def go():
        arrivals = download_new.Arrivals(None, {str(WANTED): "wanted"}, scan, since="start")
        arrivals.opened.add("wanted")
        await arrivals._scan_creator("wanted", {"timeline": {"1", "2", "3"}})
        assert not arrivals.opened

    asyncio.run(go())
    assert made == [("wanted", ["timeline"], ["1", "2", "3"]), ("wanted", ["timeline"], "start")]


def test_watch_with_creators_named_leaves_the_saved_list_out():
    from ofscraper.utils.live import runtime

    def only_named(**given):
        return runtime.options(SimpleNamespace(live_watch=True, **given))["watch_only_named"]

    assert only_named(watch_areas=("posts",), usernames=["alice"])
    assert not only_named(watch_areas=("posts",), usernames=["ALL"])
    # --live-watch without --watch-areas: the saved list adds to --download-new
    assert not only_named(usernames=["alice"])


@pytest.mark.parametrize("reply", [
    post(True, author=OTHER), post(False), post(), Response(404), Response(500), ConnectionError("no answer"), {},
])
def test_nothing_is_scanned_for_a_post_that_cant_be_downloaded_or_is_someone_elses(reply):
    assert scans(OnlyFans(post=[reply]), POSTED) == []


def test_a_lookup_that_failed_is_tried_again():
    assert scans(OnlyFans(post=[Response(500), post(True)]), POSTED) == [("wanted", ["timeline"], [])]


def test_messages_need_no_lookup():
    site = OnlyFans()
    sent = [message(True), message(True, uid=OTHER), message(False, price=9), message()]
    assert scans(site, *(event("api2_chat_message", m) for m in sent)) == [("wanted", ["messages"], [])]
    assert site.asked == []


def test_media_still_being_prepared_is_waited_for():
    ready = {"list": [message(True, isMediaReady=True)]}
    site = OnlyFans(message=[{"list": [message(False, isMediaReady=False)]}, ready])
    assert scans(site, event("api2_chat_message", message(False, isMediaReady=False))) == [("wanted", ["messages"], [])]
    assert len(site.asked) == 2


def test_a_creator_removed_while_their_media_is_prepared_isnt_scanned():
    creators = {str(WANTED): "wanted"}
    site = OnlyFans(post=[post(True, isMediaReady=False), post(True)])

    class Removed(OnlyFans):
        def requests_async(self, url=None, **more):
            if len(self.asked) == 1:
                creators.clear()
            return super().requests_async(url, **more)

    async def go():
        arrivals = download_new.Arrivals(Removed(**site.replies), creators)
        await arrivals._post("7")
        assert arrivals.jobs == {}

    asyncio.run(go())


def test_a_creator_removed_while_their_scan_waits_isnt_scanned():
    made = []

    async def scan(command):
        made.append(command[0])
        creators.pop("202", None)  # removed during the first one's scan
        return 0

    creators = {"101": "wanted", "202": "removed", "303": "last"}

    async def go():
        arrivals = download_new.Arrivals(None, creators, scan)
        for name in list(creators.values()):
            arrivals.add(name, download_new.TIMELINE)
        worker = asyncio.create_task(arrivals.scans())
        async with asyncio.timeout(10):
            while "last" not in made:
                await asyncio.sleep(0.01)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(go())
    assert made == ["wanted", "last"]


def test_a_scan_waits_for_the_daemon_pass():
    made = []

    async def scan(command):
        made.append(command)
        return 0

    async def go():
        arrivals = download_new.Arrivals(None, {str(WANTED): "wanted"}, scan)
        with turns.scanning():
            worker = asyncio.create_task(arrivals.scans())
            arrivals.add("wanted", "timeline")
            await asyncio.sleep(0.1)
            assert made == []
        async with asyncio.timeout(10):
            while not made:
                await asyncio.sleep(0.01)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        with turns.scanning():  # given back
            pass

    asyncio.run(go())


def test_the_scan_keeps_the_users_options_but_not_those_of_the_watch(monkeypatch):
    monkeypatch.undo()
    raw = [
        "-r", "work", "--live-watch", "--download-new", "a,b", "--mark-read=c", "-d30", "-u", "ALL", "-a", "like",
        "-o", "stories", "--after", "2020", "--force-all", "--last-seen-after", "2024", "-ba", "-mt", "images", "-p", "low",
    ]
    command = download_new.scan_command("wanted", {"timeline": set(), "messages": set()}, raw_argv=raw)
    assert command[command.index("--usernames"):] == [
        "--usernames", "wanted", "--action", "download", "--posts", "messages,timeline",
        "-r", "work", "-ba", "-mt", "images", "-p", "low",
    ]
    assert download_new.scan_command("wanted", ["timeline"], {"7"}, raw_argv=[])[-2:] == ["--post-id", "7"]
    assert download_new.scan_command("wanted", ["timeline"], everything=True, raw_argv=[])[-2:] == ["--after", "2000"]


def test_the_scan_drops_a_date_range_as_it_drops_after_and_before(monkeypatch):
    monkeypatch.undo()
    raw = ["--date", "2026-01-01..", "-p", "low", "--date=2025-01-01..2025-02-01"]
    # a scan from the first post adds --after, which --date can't be used with
    command = download_new.scan_command("wanted", ["timeline"], everything=True, raw_argv=raw)
    assert not [arg for arg in command if arg.startswith("--date")]
    assert command[-4:] == ["--after", "2000", "-p", "low"]


@pytest.mark.slow
def test_a_scan_runs_in_its_own_process_and_stops_with_the_watch(tmp_path, monkeypatch):
    monkeypatch.setattr(download_new.common_paths, "get_profile_path", lambda: tmp_path)
    started = tmp_path / "started"
    code = f"import os, pathlib, time; pathlib.Path({str(started)!r}).write_text(os.environ['OFSC_STATUS_FILE']); "

    async def go():
        assert await download_new._run([sys.executable, "-c", code + "raise SystemExit(4)"]) == 4
        assert started.read_text() == str(tmp_path / "download_new_status.json")
        started.unlink()
        ended = tmp_path / "ended"
        task = asyncio.create_task(download_new._run(
            [sys.executable, "-c", code + f"time.sleep(8); pathlib.Path({str(ended)!r}).touch()"]))
        async with asyncio.timeout(20):
            while not started.exists():
                await asyncio.sleep(0.05)
        began = asyncio.get_running_loop().time()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert asyncio.get_running_loop().time() - began < 6
        assert not ended.exists()

    asyncio.run(go())
    assert "OFSC_STATUS_FILE" not in os.environ


def newest(*posts):
    return {"list": [{"id": n, "media": [{"id": n * 10, "canView": can}]} for n, can in enumerate(posts, 1)]}


@pytest.mark.parametrize("page, locked, expected", [
    # nothing opened: still locked, or never locked, or new to the database
    (newest(False, True, True), {1: True, 2: False}, []),
    # one opened, as for a sale
    (newest(True, False, True), {1: True, 2: True}, [("wanted", ["timeline"], []), ("wanted", ["timeline"], ["1"])]),
    # the account now charges for the subscription
    (newest(True, True, True, True), dict.fromkeys(range(1, 5), True),
     [("wanted", ["archived", "pinned", "streams", "timeline"], "all")]),
    (Response(500), {1: True}, []),
])
def test_locked_posts_that_opened_are_downloaded_once(monkeypatch, page, locked, expected):
    rows = [{"post_id": n, "media_id": n * 10, "unlocked": not is_locked} for n, is_locked in locked.items()]

    async def saved(**_):
        return rows

    monkeypatch.setattr(download_new, "get_model_media_status", saved)
    made = []

    async def scan(command):
        made.append(command)
        return 0

    async def go():
        arrivals = download_new.Arrivals(OnlyFans(newest=[page]), {str(WANTED): "wanted"}, scan)
        worker = asyncio.create_task(arrivals.scans())
        for _ in range(2):  # the second check finds the same
            await arrivals.check_locked()
            await asyncio.sleep(0.05)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(go())
    assert made == expected


def test_a_creator_never_downloaded_has_nothing_to_compare_and_gets_no_database(monkeypatch, tmp_path):
    db = tmp_path / "user_data.db"
    monkeypatch.setattr(download_new.wrapper.placeholder, "databasePlaceholder", lambda **_: SimpleNamespace(
        databasePathHelper=lambda *_, **__: db))
    arrivals = download_new.Arrivals(OnlyFans(newest=[newest(True)]), {str(WANTED): "wanted"})
    asyncio.run(arrivals.check_locked())
    assert arrivals.jobs == {}
    assert list(tmp_path.iterdir()) == []


def test_without_a_creator_no_post_is_looked_up():
    """The socket tells about every creator's posts, and looking one up is a request."""
    site = OnlyFans(post=[post(True)])

    async def go():
        arrivals = download_new.Arrivals(site, {})
        arrivals.on_post("7")
        assert not arrivals.tasks

    asyncio.run(go())
    assert site.asked == []


def test_the_option_takes_several_names_and_needs_live_watch():
    got = {}

    @cloup.command()
    @automatic.download_new_option
    def command(download_new):
        got["names"] = download_new

    assert CliRunner().invoke(command, ["--download-new", "a,b", "--download-new", "c"]).exit_code == 0
    assert sorted(got["names"]) == ["a", "b", "c"]
    with pytest.raises(cloup.UsageError, match="--download-new needs --live-watch"):
        check_live_watch_options({"download_new": ["a"]})
    check_live_watch_options({"download_new": ["a"], "live_watch": True})
    check_live_watch_options({"watch_areas": ("posts",), "live_watch": True})
    with pytest.raises(cloup.UsageError, match="--watch-areas needs --live-watch"):
        check_live_watch_options({"watch_areas": ("posts",), "live_watch": False})


def test_arrivals_differentiates_posts_and_messages():
    async def run():
        scans = []

        async def fake_scan(cmd):
            scans.append(cmd)
            return 0

        # Posts only: ignores message events
        posts_only = download_new.Arrivals(
            None,
            {"1": "a_creator"},
            scan=fake_scan,
            areas=("posts",),
            mediatypes=("Videos",),
        )
        posts_only.on_message({"id": "m1", "fromUser": {"id": 1}, "media": [{"id": 10, "canView": True}]})
        assert not posts_only.tasks
        assert not posts_only.jobs

        # Messages only: ignores post events and locked-post checks
        msgs_only = download_new.Arrivals(
            None,
            {"1": "a_creator"},
            scan=fake_scan,
            areas=("messages",),
            mediatypes=("Images",),
        )
        msgs_only.on_post("p1")
        assert not msgs_only.tasks
        await msgs_only.check_locked()
        assert not msgs_only.jobs

    asyncio.run(run())


def test_watch_list_resolves_all_token(tmp_path, monkeypatch):
    from ofscraper.sites.onlyfans.watch_list import WatchList

    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr("ofscraper.utils.paths.common.get_config_path", lambda: cfg)

    async def fake_all(_c):
        return {"10": "alice", "20": "bob"}

    async def run():
        wl = WatchList(["all"], lambda config=None: [], "missing {}", all_creators=fake_all)
        task = asyncio.create_task(wl.follow(None))
        try:
            await asyncio.wait_for(wl.looked_up.wait(), timeout=2.0)
            assert wl.is_all is True
            assert wl.creators == {"10": "alice", "20": "bob"}
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_watch_verb_command_line():
    from ofscraper.commands import verbs

    # Default: all creators, all areas
    argv = verbs.command_line("watch", [])
    assert "--live-watch" in argv
    assert "-u" in argv and "ALL" in argv
    assert "--download-new" in argv and "all" in argv
    assert "--watch-areas" in argv and "posts,messages,live" in argv

    # Specific creators, messages only, videos only
    argv2 = verbs.command_line("watch", ["a_creator", "b_creator", "--areas", "messages", "-mt", "videos"])
    assert "--live-watch" in argv2
    assert "--watch-areas" in argv2 and "messages" in argv2
    assert "--download-new" in argv2 and "a_creator,b_creator" in argv2
    assert "-mt" in argv2 and "videos" in argv2

    # TUI mode
    argv3 = verbs.command_line("watch", ["a_creator", "--areas", "posts", "--tui"])
    assert argv3[0] == "live_tui"
    assert "--download-new" in argv3 and "a_creator" in argv3
    assert "--watch-areas" in argv3 and "posts" in argv3

    # Explicit -u flag must NOT inject --download-new all
    argv4 = verbs.command_line("watch", ["-u", "a_creator"])
    assert "--download-new" in argv4
    dl_idx = argv4.index("--download-new")
    assert argv4[dl_idx + 1] == "a_creator"

    # Mixing positional and -u includes BOTH creators for livestreams and download-new
    argv5 = verbs.command_line("watch", ["a_creator", "-u", "b_creator"])
    assert "-u" in argv5
    u_vals = [argv5[i + 1] for i, tok in enumerate(argv5[:-1]) if tok == "-u"]
    assert "a_creator" in u_vals and "b_creator" in u_vals
    dl_idx5 = argv5.index("--download-new")
    assert argv5[dl_idx5 + 1] == "a_creator,b_creator"

    # "all" with a name still watches everyone's livestreams
    for argv6 in (verbs.command_line("watch", ["all", "-u", "a_creator"]), verbs.command_line("watch", ["-u", "all"])):
        u_vals = [argv6[i + 1].lower() for i, tok in enumerate(argv6[:-1]) if tok == "-u"]
        assert u_vals.count("all") == 1
        assert argv6[argv6.index("--download-new") + 1] == "all"

    # Conflicting flags raise VerbError
    for bad in (["--once"], ["--live"], ["--action", "like"]):
        with pytest.raises(verbs.VerbError):
            verbs.command_line("watch", bad)


@pytest.mark.parametrize("transport", ["aiohttp", "curl"])
def test_watch_list_survives_http_client_errors(tmp_path, monkeypatch, caplog, transport):
    import aiohttp

    import ofscraper.managers.sessionmanager.curl_transport as curl_transport
    from ofscraper.sites.onlyfans.watch_list import WatchList

    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr("ofscraper.utils.paths.common.get_config_path", lambda: cfg)

    calls = 0

    async def flaky_all(_c):
        nonlocal calls
        calls += 1
        if calls == 1:
            if transport == "curl":
                raise curl_transport.CurlError("dropped")
            raise aiohttp.ClientConnectionError("dropped")
        return {"10": "a_creator"}

    async def run():
        wl = WatchList(["all"], lambda config=None: [], "missing {}", all_creators=flaky_all)
        task = asyncio.create_task(wl.follow(None))
        try:
            await asyncio.wait_for(wl.looked_up.wait(), timeout=2.0)
            assert not task.done()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with caplog.at_level("WARNING"):
        asyncio.run(run())
    assert "Couldn't refresh active creators for watch list" in caplog.text


@pytest.mark.parametrize("verb", ["watch", "live"])
def test_live_watch_with_tui_is_left_out_as_live_tui_always_watches(verb):
    from ofscraper.commands import verbs

    argv = verbs.command_line(verb, ["a_creator", "--tui", "--live-watch"])
    assert argv[0] == "live_tui"
    assert "--live-watch" not in argv
    # live_tui itself accepts what's left
    verbs._live_tui().make_context("live_tui", argv[1:])


@pytest.mark.parametrize("once", ["--once", "--live"])
def test_live_tui_cant_check_once_and_watch(once):
    from ofscraper.commands import verbs

    with pytest.raises(verbs.VerbError, match="doesn't go with --live-watch"):
        verbs.command_line("live", ["--tui", once, "--live-watch"])


def test_watch_leaves_the_words_after_two_dashes_as_they_are():
    from ofscraper.commands import verbs

    argv = verbs.command_line("watch", ["--areas", "posts", "--", "--areas"])
    assert argv[argv.index("-u") + 1] == "--areas"
    assert argv[argv.index("--watch-areas") + 1] == "posts"
