"""The creators --mark-read and --download-new are for can change while the watcher runs."""

import asyncio
import contextlib
import json

import pytest

import ofscraper.main.open.load  # noqa: F401
import ofscraper.utils.config.data as data
import ofscraper.utils.config.file as config_file
import ofscraper.utils.config.schema as schema
import ofscraper.utils.paths.common as common_paths
from ofscraper.sites.onlyfans import download_new, mark_read, watch_list

IDS = {"first": 101, "second": 202}


class Response:
    def __init__(self, status, body=None):
        self.status, self.body = status, body

    async def json_(self):
        return self.body


class OnlyFans:
    def __init__(self):
        self.asked, self.marked = [], []
        self.failing = 0  # lookups that fail before one works

    @contextlib.asynccontextmanager
    async def requests_async(self, url=None, method="get", **_):
        if method == "post":
            self.marked.append(int(url.split("/")[-2]))
            yield Response(200, {"success": True})
        elif "/chats/" in url:
            yield Response(200, {"unreadMessagesCount": 1})
        elif "/posts" in url:
            yield Response(200, {"list": []})
        else:
            name = url.rsplit("/", 1)[1]
            self.asked.append(name)
            if self.failing:
                self.failing -= 1
                raise ConnectionError("no answer")
            yield Response(200, {"id": IDS[name]}) if name in IDS else Response(404)


@pytest.fixture
def config(monkeypatch, tmp_path):
    path = tmp_path / "config.json"
    monkeypatch.setattr(common_paths, "get_config_path", lambda: path)
    monkeypatch.setattr(watch_list, "LOOK_EVERY", 0.01)

    def write(text):
        path.write_text(text if isinstance(text, str) else json.dumps({"live_options": text}), encoding="utf-8")

    write({})
    return write


async def until(condition):
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.01)


@contextlib.asynccontextmanager
async def running(work):
    task = asyncio.create_task(work)
    try:
        yield task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_creators_are_added_and_removed_while_it_runs(config):
    async def go():
        site = OnlyFans()
        wanted = watch_list.WatchList(["First"], data.get_live_download_new, "{} wasn't found")
        async with running(wanted.follow(site)):
            await until(lambda: wanted.creators == {"101": "first"})
            config({"download_new": ["@second"]})
            await until(lambda: wanted.creators == {"101": "first", "202": "second"})
            config('{"live_options": {"download_new": ["sec')  # saved halfway through an edit
            await asyncio.sleep(0.05)
            assert len(wanted.creators) == 2
            config({"download_new": []})
            await until(lambda: wanted.creators == {"101": "first"})
        assert site.asked == ["first", "second"]

    asyncio.run(go())


def test_a_creator_that_isnt_found_is_named_once(config, caplog):
    async def go():
        wanted = watch_list.WatchList([], data.get_live_mark_read, "{} wasn't found")
        async with running(wanted.follow(OnlyFans())):
            config({"mark_read": ["gone"]})
            await until(lambda: "gone wasn't found" in caplog.text)
            config({"mark_read": ["gone", "first"]})
            await until(lambda: wanted.creators)
        assert caplog.text.count("gone wasn't found") == 1

    asyncio.run(go())


def test_a_creator_whose_lookup_failed_is_tried_again(config, caplog, monkeypatch):
    monkeypatch.setattr(watch_list, "RETRY_EVERY", 0.02, raising=False)

    async def go():
        site = OnlyFans()
        site.failing = 3
        wanted = watch_list.WatchList([], data.get_live_download_new, "{} wasn't found")
        async with running(wanted.follow(site)):
            config({"download_new": ["first"]})
            await until(lambda: wanted.creators == {"101": "first"})
            await asyncio.sleep(0.1)
        assert site.asked == ["first"] * 4
        assert "wasn't found" not in caplog.text
        assert caplog.text.count("first couldn't be looked up") == 1

    asyncio.run(go())


def test_the_same_creators_in_another_order_are_no_change(config):
    async def go():
        wanted = watch_list.WatchList([], data.get_live_download_new, "{} wasn't found")
        async with running(wanted.follow(OnlyFans())):
            config({"download_new": ["first", "second"]})
            await until(lambda: len(wanted.creators) == 2 and wanted.changed.is_set())
            wanted.changed.clear()
            config({"download_new": ["second", "first", "@first"]})
            await asyncio.sleep(0.1)
            assert not wanted.changed.is_set()

    asyncio.run(go())


def test_a_chat_added_later_is_read_at_once(config):
    async def go():
        site = OnlyFans()
        wanted = watch_list.WatchList([], data.get_live_mark_read, mark_read.NOT_FOUND)
        async with running(mark_read.run(site, wanted, asyncio.Queue())):
            await asyncio.sleep(0.05)
            assert site.marked == []
            config({"mark_read": ["second"]})
            await until(lambda: site.marked)
        assert set(site.marked) == {202}

    asyncio.run(go())


def test_a_creator_added_later_gets_downloads(config, monkeypatch):
    compared = []

    async def newly_open(self, uid, name):
        compared.append(name)
        return set()

    monkeypatch.setattr(download_new.Arrivals, "_newly_open", newly_open)

    async def go():
        handlers = {}
        wanted = watch_list.WatchList([], data.get_live_download_new, download_new.NOT_FOUND)
        async with running(download_new.run(OnlyFans(), wanted, handlers)):
            await until(lambda: handlers)
            config({"download_new": "first, second"})
            await until(lambda: compared == ["first", "second"])

    asyncio.run(go())


def test_a_list_of_only_spaces_is_empty_and_not_warned_about():
    assert not config_file._replaced("   ", [], [])
    assert config_file._replaced(5, [], [])


def test_the_lists_stay_in_the_config():
    written = schema.get_current_config_schema({"live_options": {"download_new": "@a, b", "mark_read": ["c", "", 5]}})
    assert written["live_options"]["download_new"] == ["@a", "b"]
    assert written["live_options"]["mark_read"] == ["c"]


def test_a_failed_creator_taken_out_and_put_back_is_looked_up_at_once(config):
    async def go():
        site = OnlyFans()
        site.failing = 1
        wanted = watch_list.WatchList([], data.get_live_download_new, "{} wasn't found")
        async with running(wanted.follow(site)):
            config({"download_new": ["first"]})
            await until(lambda: site.asked == ["first"])
            config({"download_new": []})
            await until(lambda: not wanted.names())
            await asyncio.sleep(0.05)
            config({"download_new": ["first", " "]})
            await until(lambda: wanted.creators == {"101": "first"})

    asyncio.run(go())
