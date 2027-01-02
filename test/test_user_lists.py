"""The account's own lists (--user-list, --black-list): paging, bad replies, and
which members they give."""

import asyncio
import re
from contextlib import asynccontextmanager, nullcontext
from types import SimpleNamespace

import pytest

import ofscraper.data.api.subscriptions.lists as lists

LISTS = -1  # the page key of the lists themselves; other keys are a list's id


class Server:
    """Replies by (list id, offset): a dict is the JSON body, a number an HTTP
    status, an exception is raised. Fails on any request not in ``pages``."""

    def __init__(self, pages):
        self.pages = pages
        self.asked = []

    @asynccontextmanager
    async def requests_async(self, *, url):
        members = re.search(r"/lists/(\d+)/users", url)
        key = (int(members[1]) if members else LISTS, int(re.search(r"offset=(\d+)", url)[1]))
        self.asked.append(key)
        reply = self.pages[key]
        if isinstance(reply, Exception):
            raise reply

        async def json_():
            return {} if isinstance(reply, int) else reply

        yield SimpleNamespace(status=reply if isinstance(reply, int) else 200, json_=json_)


@pytest.fixture
def serve(monkeypatch):
    def _serve(pages):
        server = Server(pages)

        @asynccontextmanager
        async def session(**kwargs):
            yield server

        monkeypatch.setattr(
            lists,
            "manager",
            SimpleNamespace(
                Manager=SimpleNamespace(session=SimpleNamespace(aget_subscription_session=session))
            ),
        )
        monkeypatch.setattr(lists.progress_utils, "setup_live", lambda *a, **k: nullcontext())
        return server

    return _serve


def page(*rows, **paging):
    return {"list": list(rows), "hasMore": False, **paging}


def user(user_id):
    return {"id": user_id, "username": f"creator_{user_id}"}


VIP, FRIENDS = {"id": 10, "name": "VIP"}, {"id": 20, "name": "Friends"}
TWO_LISTS = {
    (LISTS, 0): page(VIP, FRIENDS),
    (10, 0): page(user(1), user(2)),
    (20, 0): page(user(2), user(3)),
}

READERS = [
    pytest.param(LISTS, lambda c, strict: lists.scrape_for_list(c, strict=strict), id="lists"),
    pytest.param(10, lambda c, strict: lists.scrape_list_members(c, VIP, strict=strict), id="members"),
]


def read(reader, server, strict):
    """(ids read, the error that ended it or None)"""
    got = []

    async def run():
        async for batch in reader(server, strict):
            got.extend(row["id"] for row in batch)

    try:
        asyncio.run(run())
    except Exception as err:  # noqa: BLE001 - returned for the test to check
        return got, err
    return got, None


def row(row_id):
    return {"id": row_id, "name": f"row {row_id}"}


@pytest.mark.parametrize("key, reader", READERS)
@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize(
    "paging, second",
    [({"nextOffset": 50}, 50), ({"nextOffset": "50"}, 50), ({"nextOffset": None}, 2), ({}, 2)],
    ids=["number", "text", "null", "absent"],
)
def test_the_next_page_starts_where_the_reply_says_or_after_this_one(key, reader, strict, paging, second):
    server = Server({
        (key, 0): page(row(1), row(2), **{**paging, "hasMore": True}),
        (key, second): page(row(3)),
    })
    assert read(reader, server, strict) == ([1, 2, 3], None)
    assert server.asked == [(key, 0), (key, second)]


@pytest.mark.parametrize("key, reader", READERS)
@pytest.mark.parametrize("next_offset", [0, "0", -5, "later", True, 1.5])
def test_a_next_page_that_does_not_move_on_ends_the_paging(key, reader, next_offset, caplog):
    pages = {(key, 0): page(row(1), hasMore=True, nextOffset=next_offset)}

    with caplog.at_level("WARNING", logger="shared"):
        assert read(reader, Server(pages), False) == ([1], None)
    assert "Incomplete user list. Paging stopped at offset 0." in caplog.text

    got, err = read(reader, Server(pages), True)
    assert got == [1]
    assert isinstance(err, RuntimeError) and "Incomplete user list" in str(err)


@pytest.mark.parametrize("key, reader", READERS)
@pytest.mark.parametrize(
    "bad, message",
    [
        (["not", "an", "object"], "unexpected response format"),
        ({"list": {"id": 1}, "hasMore": True}, "unexpected response format"),
        (asyncio.TimeoutError("slow"), "slow"),
        (ValueError("not JSON"), "not JSON"),
    ],
    ids=["not an object", "list not a list", "timeout", "other error"],
)
def test_a_bad_page_keeps_the_earlier_ones_or_is_raised_when_strict(key, reader, bad, message):
    pages = {(key, 0): page(row(1), hasMore=True, nextOffset=1), (key, 1): bad}

    assert read(reader, Server(pages), False) == ([1], None)

    got, err = read(reader, Server(pages), True)
    assert got == [1]
    assert message in str(err)


@pytest.mark.parametrize("key, reader", READERS)
def test_an_http_error_is_raised_when_strict(key, reader):
    got, err = read(reader, Server({(key, 0): 500}), True)
    assert got == []
    assert "HTTP 500" in str(err)


@pytest.mark.parametrize("key, reader", READERS)
def test_a_null_list_is_an_empty_one(key, reader):
    assert read(reader, Server({(key, 0): {"list": None, "hasMore": False}}), True) == ([], None)


@pytest.mark.parametrize("names", [None, [], ["main"], ["ofscraper.main", "main"]])
def test_no_lists_are_read_without_a_list_of_the_users_own(serve, patch_settings, names):
    patch_settings(userlist=names)
    server = serve({})
    assert lists.get_otherlist() == []
    assert server.asked == []


def test_only_the_named_lists_are_read_and_a_creator_in_two_is_given_once(serve, patch_settings):
    patch_settings(userlist=["vip"])
    server = serve(TWO_LISTS)
    assert [u["id"] for u in lists.get_otherlist()] == [1, 2]
    assert server.asked == [(LISTS, 0), (10, 0)]

    patch_settings(userlist=["vip", "friends", "no such list"])
    serve(TWO_LISTS)
    assert sorted(u["id"] for u in lists.get_otherlist()) == [1, 2, 3]


def test_user_list_carries_on_when_one_lists_members_cannot_be_read(serve, patch_settings):
    patch_settings(userlist=["vip", "friends"])
    serve({**TWO_LISTS, (10, 0): ValueError("not JSON")})
    assert sorted(u["id"] for u in lists.get_otherlist()) == [2, 3]


def test_blacklist_gives_the_members_ids(serve, patch_settings):
    patch_settings(blacklist=["vip", " Friends "])
    serve(TWO_LISTS)
    assert lists.get_blacklist() == {1, 2, 3}


def test_no_blacklist_asks_for_nothing(serve, patch_settings):
    patch_settings(blacklist=[])
    server = serve({})
    assert lists.get_blacklist() == set()
    assert server.asked == []


@pytest.mark.parametrize(
    "names, pages, message",
    [
        (["vip", "gone"], TWO_LISTS, "Could not find these lists: gone"),
        (["vip"], {(LISTS, 0): 503}, "HTTP 503"),
        (["vip", "friends"], {**TWO_LISTS, (20, 0): 503}, "HTTP 503"),
    ],
    ids=["missing list", "lists unreadable", "members unreadable"],
)
def test_a_blacklist_that_cannot_be_read_in_full_is_an_error(serve, patch_settings, names, pages, message):
    # carrying on would scrape creators the user asked to leave out
    patch_settings(blacklist=names)
    serve(pages)
    with pytest.raises(RuntimeError, match=message):
        lists.get_blacklist()


@pytest.mark.parametrize("key, reader", READERS)
def test_a_row_that_isnt_an_object_is_left_out_or_raised_when_strict(key, reader):
    # the next page still starts after every row the site sent
    pages = {(key, 0): page(row(1), None, "odd", hasMore=True), (key, 3): page(row(2))}
    assert read(reader, Server(pages), False) == ([1, 2], None)

    got, err = read(reader, Server(pages), True)
    assert got == []
    assert "unexpected response format" in str(err)


def test_a_list_without_a_name_doesnt_hide_the_others(serve, patch_settings):
    patch_settings(userlist=["vip"])
    serve({(LISTS, 0): page({"id": 30}, {"id": 40, "name": None}, VIP), (10, 0): page(user(1))})
    assert [u["id"] for u in lists.get_otherlist()] == [1]
