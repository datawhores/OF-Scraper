"""--mark-read: chosen creators' chats are marked as read. The socket has its own tests."""

import asyncio
import contextlib

import cloup
import pytest
from click.testing import CliRunner

import ofscraper.main.open.load  # noqa: F401
from ofscraper.sites.onlyfans import mark_read
from ofscraper.sites.onlyfans.watch_list import WatchList
from ofscraper.utils.args.parse.arguments import automatic
from ofscraper.utils.args.parse.group_bundles.main import check_live_watch_options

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

    def __init__(self, unread=None):
        self.unread = unread or {}
        self.marked = []
        self.fail_marks = 0

    @contextlib.asynccontextmanager
    async def requests_async(self, url=None, method="get", **_):
        yield self.answer(url, method)

    def answer(self, url, method):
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
    return {"id": 1, "fromUser": {"id": uid}, "price": 5, "isTip": True}


async def until(condition):
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.01)


@contextlib.asynccontextmanager
async def running(site, names, *arrived):
    messages = asyncio.Queue()
    for m in arrived:
        messages.put_nowait(m)
    wanted = WatchList(names, lambda config: [], mark_read.NOT_FOUND)
    task = asyncio.create_task(mark_read.run(site, wanted, messages))
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_a_message_from_a_named_creator_is_marked_and_nobody_elses():
    async def go():
        site = OnlyFans()
        async with running(site, ["@Noisy"], None, {}, message(OTHER), message(NOISY)):
            await until(lambda: site.marked)
        assert site.marked == [NOISY]

    asyncio.run(go())


def test_what_was_unread_at_the_start_is_marked():
    async def go():
        site = OnlyFans(unread={NOISY: 4, OTHER: 2})
        async with running(site, ["noisy"]):
            await until(lambda: site.marked)
        assert site.unread == {NOISY: 0, OTHER: 2}

    asyncio.run(go())


def test_a_failed_mark_doesnt_stop_the_next():
    async def go():
        site = OnlyFans()
        site.fail_marks = 1
        async with running(site, ["noisy"], message(NOISY), message(NOISY)):
            await until(lambda: site.marked)

    asyncio.run(go())


def test_a_creator_that_isnt_found_is_named(caplog):
    async def go():
        async with running(OnlyFans(), ["gone"]):
            await until(lambda: "gone wasn't found" in caplog.text)

    asyncio.run(go())


def test_the_option_takes_several_names_and_needs_live_watch():
    got = {}

    @cloup.command()
    @automatic.mark_read_option
    def command(mark_read):
        got["names"] = mark_read

    assert CliRunner().invoke(command, ["--mark-read", "a,@b", "--mark-read", "a c"]).exit_code == 0
    assert sorted(mark_read.clean_names(got["names"])) == ["a", "b", "c"]
    with pytest.raises(cloup.UsageError, match="--live-watch"):
        check_live_watch_options({"mark_read": ["a"]})
    check_live_watch_options({"mark_read": ["a"], "live_watch": True})
    check_live_watch_options({})
