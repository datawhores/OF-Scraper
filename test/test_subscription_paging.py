import asyncio
from contextlib import asynccontextmanager
from math import ceil
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest

import ofscraper.data.api.subscriptions.subscriptions as subscriptions

WORKERS = [
    (subscriptions.scrape_subscriptions_active, "subscriptionsActiveEP"),
    (subscriptions.scrape_subscriptions_disabled, "subscriptionsExpiredEP"),
]


# what OnlyFans sends with every creator; without them each page is warned about
CREATOR = {
    "username": "a_creator",
    "avatar": None,
    "header": None,
    "currentSubscribePrice": 0,
    "subscribePrice": 0,
    "subscribedByExpireDate": None,
    "isRestricted": False,
}


class SubscriptionServer:
    def __init__(self, raw_total, page_size, hidden=()):
        self.raw_total = raw_total
        self.page_size = page_size
        self.hidden = set(hidden)
        self.offsets = []

    @asynccontextmanager
    async def requests_async(self, *, url):
        query = parse_qs(urlsplit(url).query)
        offset = int(query["offset"][0])
        limit = int(query.get("limit", [self.page_size])[0])
        self.offsets.append(offset)

        async def json_():
            return {
                "list": [
                    {"id": item, **CREATOR}
                    for item in range(offset, min(offset + limit, self.raw_total))
                    if item not in self.hidden
                ],
                "hasMore": offset + limit < self.raw_total,
            }

        yield SimpleNamespace(status=200, json_=json_)


def collect(worker, server):
    async def run():
        return [item["id"] async for batch in worker(server) for item in batch]

    return asyncio.run(run())


def override_endpoint(monkeypatch, key, endpoint):
    original = subscriptions.of_env.getattr
    monkeypatch.setattr(
        subscriptions.of_env,
        "getattr",
        lambda name, *args, **kwargs: (
            endpoint if name == key else original(name, *args, **kwargs)
        ),
    )


@pytest.mark.parametrize("worker,endpoint_key", WORKERS, ids=["active", "expired"])
@pytest.mark.parametrize("raw_total", [30, 34])
def test_short_pages_advance_by_requested_limit(worker, endpoint_key, raw_total):
    server = SubscriptionServer(raw_total, 10, hidden=range(2, raw_total, 4))

    assert collect(worker, server) == [
        item for item in range(raw_total) if item not in server.hidden
    ]
    assert server.offsets == list(range(0, raw_total, 10))
    assert len(server.offsets) == ceil(raw_total / 10)


@pytest.mark.parametrize("worker,endpoint_key", WORKERS, ids=["active", "expired"])
def test_custom_endpoint_limit(monkeypatch, worker, endpoint_key):
    override_endpoint(
        monkeypatch, endpoint_key, "https://example.test/subscriptions?limit=7&offset={}"
    )
    server = SubscriptionServer(19, 7, hidden=[2, 5, 8, 12, 16])

    assert collect(worker, server) == [
        item for item in range(19) if item not in server.hidden
    ]
    assert server.offsets == [0, 7, 14]


@pytest.mark.parametrize("worker,endpoint_key", WORKERS, ids=["active", "expired"])
def test_custom_endpoint_without_limit(monkeypatch, worker, endpoint_key):
    override_endpoint(
        monkeypatch, endpoint_key, "https://example.test/subscriptions?offset={}"
    )
    server = SubscriptionServer(8, 3)

    assert collect(worker, server) == list(range(8))
    assert server.offsets == [0, 3, 6]


@pytest.mark.parametrize("worker,endpoint_key", WORKERS, ids=["active", "expired"])
def test_empty_page_with_has_more_reads_later_pages(worker, endpoint_key):
    hidden_count = (subscriptions.MAX_EMPTY_PAGES - 1) * 10
    raw_total = hidden_count + 11
    server = SubscriptionServer(raw_total, 10, hidden=range(hidden_count))

    assert collect(worker, server) == list(range(hidden_count, raw_total))
    assert server.offsets == list(range(0, raw_total, 10))


@pytest.mark.parametrize("worker,endpoint_key", WORKERS, ids=["active", "expired"])
def test_empty_page_without_has_more_stops(worker, endpoint_key):
    server = SubscriptionServer(10, 10, hidden=range(10))

    assert collect(worker, server) == []
    assert server.offsets == [0]


class EmptyPageServer:
    def __init__(self, nonempty_pages=()):
        self.nonempty_pages = set(nonempty_pages)
        self.offsets = []

    @asynccontextmanager
    async def requests_async(self, *, url):
        offset = int(parse_qs(urlsplit(url).query)["offset"][0])
        self.offsets.append(offset)
        assert len(self.offsets) <= 50, "Paging did not stop"

        async def json_():
            return {
                "list": (
                    [{"id": offset}] if len(self.offsets) in self.nonempty_pages else []
                ),
                "hasMore": True,
            }

        yield SimpleNamespace(status=200, json_=json_)


@pytest.mark.parametrize("worker,endpoint_key", WORKERS, ids=["active", "expired"])
def test_consecutive_empty_pages_stop(worker, endpoint_key, caplog):
    server = EmptyPageServer()
    max_empty_pages = subscriptions.MAX_EMPTY_PAGES

    with caplog.at_level("DEBUG", logger="shared"):
        assert collect(worker, server) == []

    assert len(server.offsets) == max_empty_pages
    account = "active" if endpoint_key == "subscriptionsActiveEP" else "expired"
    assert (
        f"{account} subscriptions offset {server.offsets[-1]}: "
        f"paging stopped after {max_empty_pages} consecutive empty pages"
    ) in caplog.text


@pytest.mark.parametrize("worker,endpoint_key", WORKERS, ids=["active", "expired"])
def test_endless_empty_pages_cost_five_requests(worker, endpoint_key):
    server = EmptyPageServer()

    assert collect(worker, server) == []
    assert server.offsets == [0, 10, 20, 30, 40]


@pytest.mark.parametrize("worker,endpoint_key", WORKERS, ids=["active", "expired"])
def test_nonempty_page_resets_empty_page_count(worker, endpoint_key):
    max_empty_pages = subscriptions.MAX_EMPTY_PAGES
    server = EmptyPageServer(nonempty_pages=[max_empty_pages])

    assert collect(worker, server) == [(max_empty_pages - 1) * 10]
    assert server.offsets == list(range(0, max_empty_pages * 2 * 10, 10))


class FixedPageServer:
    def __init__(self, count):
        self.count = count
        self.offsets = []

    @asynccontextmanager
    async def requests_async(self, *, url):
        offset = int(parse_qs(urlsplit(url).query)["offset"][0])
        self.offsets.append(offset)
        assert len(self.offsets) <= 2, "Paging did not advance"

        async def json_():
            return {
                "list": [{"id": item} for item in range(offset, offset + self.count)],
                "hasMore": offset == 0,
            }

        yield SimpleNamespace(status=200, json_=json_)


@pytest.mark.parametrize("worker,endpoint_key", WORKERS, ids=["active", "expired"])
@pytest.mark.parametrize("limit", ["0", "-1", "invalid", "1.5"])
def test_invalid_limit_falls_back_to_count(monkeypatch, worker, endpoint_key, limit):
    override_endpoint(
        monkeypatch, endpoint_key,
        f"https://example.test/subscriptions?limit={limit}&offset={{}}",
    )
    server = FixedPageServer(2)

    assert collect(worker, server) == [0, 1, 2, 3]
    assert server.offsets == [0, 2]


@pytest.mark.parametrize("worker,endpoint_key", WORKERS, ids=["active", "expired"])
@pytest.mark.parametrize("limit", ["0", "-1", "invalid", "1.5", None])
def test_empty_page_without_positive_step_stops(
    monkeypatch, worker, endpoint_key, limit
):
    query = "" if limit is None else f"limit={limit}&"
    override_endpoint(
        monkeypatch, endpoint_key,
        f"https://example.test/subscriptions?{query}offset={{}}",
    )
    server = FixedPageServer(0)

    assert collect(worker, server) == []
    assert server.offsets == [0]


class TimeoutServer:
    @asynccontextmanager
    async def requests_async(self, *, url):
        raise asyncio.TimeoutError()
        yield  # pragma: no cover


@pytest.mark.parametrize("worker,endpoint_key", WORKERS, ids=["active", "expired"])
def test_strict_timeout_logs_before_raising(worker, endpoint_key, caplog):
    async def run():
        return [item async for batch in worker(TimeoutServer(), strict=True) for item in batch]

    with caplog.at_level("DEBUG", logger="shared"):
        with pytest.raises(asyncio.TimeoutError):
            asyncio.run(run())

    assert "Task timed out" in caplog.text


def test_active_accepts_positional_strict():
    async def run():
        return [
            item
            async for batch in subscriptions.scrape_subscriptions_active(
                TimeoutServer(), 0, True
            )
            for item in batch
        ]

    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(run())


def test_parallel_subscription_paging_fetches_all_known_offsets_and_tail():
    server = SubscriptionServer(25, 10)

    async def run():
        return [
            item
            async for batch in subscriptions._scrape_subscriptions_parallel(
                server, "subscriptionsExpiredEP", "expired", 20, strict=True
            )
            for item in batch
        ]

    # subscribe_count=20 fetches offsets 0 and 10 in parallel, then follows hasMore to offset 20
    items = asyncio.run(run())
    assert [u["id"] for u in items] == list(range(25))
    assert server.offsets == [0, 10, 20]


def test_active_helper_handles_none_subscribe_count():
    server = SubscriptionServer(15, 10)
    items = asyncio.run(subscriptions.activeHelper(None, server, strict=True))
    assert [u["id"] for u in items] == list(range(15))
    assert server.offsets == [0, 10]


def test_parallel_subscription_paging_stops_after_has_more_false():
    # Inflated subscribe_count (200 -> 20 pages) must stop after the first window
    # sees hasMore=False rather than firing 20 redundant requests.
    server = SubscriptionServer(15, 10)

    async def run():
        return [
            item
            async for batch in subscriptions._scrape_subscriptions_parallel(
                server, "subscriptionsExpiredEP", "expired", 200, strict=True
            )
            for item in batch
        ]

    items = asyncio.run(run())
    assert [u["id"] for u in items] == list(range(15))
    assert len(server.offsets) <= subscriptions._PARALLEL_WINDOW


def test_parallel_subscription_paging_cancels_sibling_tasks_on_strict_error():
    cancelled = False
    started = asyncio.Event()

    class SlowSiblingFailServer:
        @asynccontextmanager
        async def requests_async(self, *, url):
            nonlocal cancelled
            offset = int(parse_qs(urlsplit(url).query)["offset"][0])
            if offset == 0:
                await started.wait()
                yield SimpleNamespace(status=500)
                return
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled = True
                raise
            yield SimpleNamespace(status=200)  # pragma: no cover

    async def run():
        async for _ in subscriptions._scrape_subscriptions_parallel(
            SlowSiblingFailServer(), "subscriptionsActiveEP", "active", 30, strict=True
        ):
            pass

    with pytest.raises(RuntimeError, match="HTTP 500"):
        asyncio.run(run())
    assert cancelled is True



@pytest.mark.parametrize("next_offset", [None, 0, -1, 5])
def test_list_members_need_an_advancing_offset(monkeypatch, next_offset):
    from unittest.mock import Mock

    from ofscraper.data.api.subscriptions import lists

    monkeypatch.setattr(lists.progress_updater, "userlist", Mock())
    server = SubscriptionServer(1, 1)
    first = {"list": [], "hasMore": True}
    if next_offset is not None:
        first["nextOffset"] = next_offset

    @asynccontextmanager
    async def pages(url):
        server.offsets.append(int(parse_qs(urlsplit(url).query)["offset"][0]))

        async def read():
            if len(server.offsets) == 1:
                return first
            return {"list": [{"id": 1}], "hasMore": False}

        yield SimpleNamespace(status=200, json_=read)

    server.requests_async = pages

    def members(client):
        return lists.scrape_list_members(client, {"id": 1, "name": "test"}, strict=True)

    if next_offset == 5:
        assert collect(members, server) == [1]
        assert server.offsets == [0, 5]
    else:
        with pytest.raises(RuntimeError, match="offset"):
            collect(members, server)
        assert server.offsets == [0]


def _list_server(first, second):
    server = SubscriptionServer(1, 1)

    @asynccontextmanager
    async def pages(url):
        server.offsets.append(int(parse_qs(urlsplit(url).query)["offset"][0]))

        async def read():
            return first if len(server.offsets) == 1 else second

        yield SimpleNamespace(status=200, json_=read)

    server.requests_async = pages
    return server


def _quiet_lists(monkeypatch):
    from unittest.mock import Mock

    from ofscraper.data.api.subscriptions import lists

    monkeypatch.setattr(lists.progress_updater, "userlist", Mock())
    return lists


def test_a_null_next_offset_falls_back_to_the_page_size(monkeypatch):
    lists = _quiet_lists(monkeypatch)
    server = _list_server(
        {"list": [{"id": 1}, {"id": 2}], "hasMore": True, "nextOffset": None},
        {"list": [{"id": 3}], "hasMore": False},
    )
    members = collect(
        lambda c: lists.scrape_list_members(c, {"id": 1, "name": "test"}, strict=True), server
    )
    assert members == [1, 2, 3]
    assert server.offsets == [0, 2]


def test_a_stalled_offset_without_strict_warns_and_keeps_what_it_has(monkeypatch, caplog):
    lists = _quiet_lists(monkeypatch)
    server = _list_server(
        {"list": [{"id": 1}], "hasMore": True, "nextOffset": 0},
        {"list": [{"id": 2}], "hasMore": False},
    )
    members = collect(lambda c: lists.scrape_list_members(c, {"id": 1, "name": "test"}), server)
    assert members == [1]
    assert server.offsets == [0]
    assert "Paging stopped at offset 0" in caplog.text


def test_user_lists_stop_on_an_empty_page_that_says_there_is_more(monkeypatch):
    lists = _quiet_lists(monkeypatch)
    server = _list_server({"list": [], "hasMore": True}, {"list": [{"id": 9}], "hasMore": False})
    with pytest.raises(RuntimeError, match="offset"):
        collect(lambda c: lists.scrape_for_list(c, strict=True), server)
    assert server.offsets == [0]


class FailingServer(SubscriptionServer):
    """Refuses every page from fail_at on, or times out when status is None."""

    def __init__(self, fail_at, status):
        super().__init__(30, 10)
        self.fail_at, self.status = fail_at, status

    @asynccontextmanager
    async def requests_async(self, *, url):
        if int(parse_qs(urlsplit(url).query)["offset"][0]) < self.fail_at:
            async with super().requests_async(url=url) as r:
                yield r
        elif self.status is None:
            raise aiohttp.ServerTimeoutError
        else:
            yield SimpleNamespace(status=self.status)


def read_all(monkeypatch, server, account):
    @asynccontextmanager
    async def session(**kwargs):
        yield server

    fake = SimpleNamespace(session=SimpleNamespace(aget_subscription_session=session))
    monkeypatch.setattr(subscriptions.manager, "Manager", fake)
    # the app adds this method to its logger
    monkeypatch.setattr(subscriptions.log, "traceback_", lambda *args: None, raising=False)
    return subscriptions.get_all_subscriptions(0, account=account)


@pytest.mark.parametrize("account", ["active", "expired"])
@pytest.mark.parametrize("status,reason", [(401, "HTTP 401"), (None, "timed out")])
def test_a_list_that_failed_to_load_isnt_shown_as_empty(monkeypatch, caplog, account, status, reason):
    assert read_all(monkeypatch, FailingServer(0, status), account) == []
    (warning,) = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert f"{account} subscriptions couldn't be loaded" in warning
    assert reason in warning


def test_the_warning_says_what_to_check(monkeypatch, caplog):
    read_all(monkeypatch, FailingServer(0, 401), "active")
    assert "auth.json" in caplog.text
    caplog.clear()
    # no answer at all: the login isn't the problem
    read_all(monkeypatch, FailingServer(0, None), "active")
    assert "Check your connection or VPN" in caplog.text and "auth.json" not in caplog.text


def test_a_list_cut_short_keeps_what_it_has_and_says_so(monkeypatch, caplog):
    found = read_all(monkeypatch, FailingServer(20, 500), "active")
    assert [user["id"] for user in found] == list(range(20))
    (warning,) = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert "incomplete" in warning and "20" in warning and "HTTP 500" in warning


@pytest.mark.parametrize("error,advice", [
    (aiohttp.ServerTimeoutError(), "Check your connection or VPN"),
    (RuntimeError("HTTP 401"), "auth.json"),
])
def test_a_creator_whose_lookup_failed_isnt_taken_for_one_not_found(monkeypatch, caplog, error, advice):
    import ofscraper.data.api.subscriptions.individual as individual

    async def lookup(c, account):
        if account == "found":
            return {"id": 1, "username": "found"}
        raise error

    @asynccontextmanager
    async def session(**kwargs):
        yield None

    fake = SimpleNamespace(session=SimpleNamespace(aget_subscription_session=session))
    monkeypatch.setattr(individual.manager, "Manager", fake)
    monkeypatch.setattr(individual.profile, "scrape_profile_helper_async", lookup)
    monkeypatch.setattr(individual.log, "traceback_", lambda *args: None, raising=False)
    assert [user["username"] for user in individual.get_subscription(["found", "lost"])] == ["found"]
    (warning,) = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert warning.startswith("lost couldn't be looked up. ") and advice in warning


def test_an_account_without_subscriptions_gets_no_warning(monkeypatch, caplog):
    assert read_all(monkeypatch, SubscriptionServer(0, 10), "active") == []
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


class RawPayloadServer:
    """Returns pre-configured JSON payloads (including malformed/non-dict ones) by page index."""

    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.offsets = []

    @asynccontextmanager
    async def requests_async(self, *, url):
        offset = int(parse_qs(urlsplit(url).query)["offset"][0])
        self.offsets.append(offset)
        payload = self.payloads.pop(0) if self.payloads else {"list": [], "hasMore": False}

        async def json_():
            return payload

        yield SimpleNamespace(status=200, json_=json_)


@pytest.mark.parametrize("worker,endpoint_key", WORKERS, ids=["active", "expired"])
@pytest.mark.parametrize("bad_payload", [[], None, "not-a-dict", 42])
def test_non_dict_subscription_page_non_strict_stops_without_attribute_error(
    worker, endpoint_key, bad_payload, caplog
):
    server = RawPayloadServer([bad_payload])
    with caplog.at_level("DEBUG", logger="shared"):
        assert collect(worker, server) == []
    assert server.offsets == [0]
    assert "unexpected format" in caplog.text


@pytest.mark.parametrize("worker,endpoint_key", WORKERS, ids=["active", "expired"])
@pytest.mark.parametrize("bad_payload", [[], None, "not-a-dict"])
def test_non_dict_subscription_page_strict_raises_runtime_error(
    worker, endpoint_key, bad_payload
):
    server = RawPayloadServer([bad_payload])

    async def run():
        return [item async for batch in worker(server, strict=True) for item in batch]

    with pytest.raises(RuntimeError, match="unexpected response format"):
        asyncio.run(run())
    assert server.offsets == [0]


@pytest.mark.parametrize("account", ["active", "expired"])
@pytest.mark.parametrize("bad_payload", [[], None])
def test_non_dict_second_page_keeps_first_page_and_warns_incomplete(
    monkeypatch, caplog, account, bad_payload
):
    server = RawPayloadServer(
        [
            {"list": [{"id": 1, "username": "a_creator"}], "hasMore": True},
            bad_payload,
        ]
    )
    found = read_all(monkeypatch, server, account)
    assert [u["id"] for u in found] == [1]
    (warning,) = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert "incomplete" in warning
    assert "unexpected response format" in warning


@pytest.mark.parametrize("worker,endpoint_key", WORKERS, ids=["active", "expired"])
@pytest.mark.parametrize("strict", [False, True], ids=["non_strict", "strict"])
def test_null_list_field_in_subscription_page_stops_cleanly(worker, endpoint_key, strict):
    server = RawPayloadServer([{"list": None, "hasMore": False}])

    async def run():
        return [item async for batch in worker(server, strict=strict) for item in batch]

    assert asyncio.run(run()) == []
    assert server.offsets == [0]


class OverlappingOffsetServer:
    """Simulates offset drift where adjacent pages repeat overlapping creator IDs."""

    def __init__(self, pages_by_offset):
        self.pages_by_offset = pages_by_offset
        self.offsets = []

    @asynccontextmanager
    async def requests_async(self, *, url):
        offset = int(parse_qs(urlsplit(url).query)["offset"][0])
        self.offsets.append(offset)
        payload = self.pages_by_offset.get(offset, {"list": [], "hasMore": False})

        async def json_():
            return payload

        yield SimpleNamespace(status=200, json_=json_)


@pytest.mark.parametrize("account", ["active", "expired"])
def test_overlapping_creator_ids_across_adjacent_pages_deduplicated_sequentially(
    monkeypatch, caplog, account
):
    server = OverlappingOffsetServer(
        {
            0: {
                "list": [
                    {"id": 1, "username": "a_creator_1"},
                    {"id": 2, "username": "a_creator_2_first"},
                ],
                "hasMore": True,
            },
            10: {
                "list": [
                    {"id": 2, "username": "a_creator_2_dup"},
                    {"id": 3, "username": "a_creator_3"},
                ],
                "hasMore": True,
            },
            20: {
                "list": [
                    {"id": 3, "username": "a_creator_3_dup"},
                    {"id": 4, "username": "a_creator_4"},
                ],
                "hasMore": False,
            },
        }
    )

    found = read_all(monkeypatch, server, account)

    assert [u["id"] for u in found] == [1, 2, 3, 4]
    assert [u["username"] for u in found] == [
        "a_creator_1",
        "a_creator_2_first",
        "a_creator_3",
        "a_creator_4",
    ]
    assert server.offsets == [0, 10, 20]
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


def test_overlapping_creator_ids_across_adjacent_pages_deduplicated_in_parallel():
    server = OverlappingOffsetServer(
        {
            0: {
                "list": [
                    {"id": 1, "username": "a_creator_1"},
                    {"id": 2, "username": "a_creator_2_first"},
                ],
                "hasMore": True,
            },
            10: {
                "list": [
                    {"id": 2, "username": "a_creator_2_dup"},
                    {"id": 3, "username": "a_creator_3"},
                ],
                "hasMore": False,
            },
        }
    )

    found = asyncio.run(subscriptions.activeHelper(20, server, strict=True))

    assert [u["id"] for u in found] == [1, 2, 3]
    assert [u["username"] for u in found] == [
        "a_creator_1",
        "a_creator_2_first",
        "a_creator_3",
    ]
    assert sorted(server.offsets) == [0, 10]


def test_malformed_list_in_subscription_response():
    server = OverlappingOffsetServer({0: {"list": "bad", "hasMore": True}})

    with pytest.raises(RuntimeError, match="unexpected response format"):
        asyncio.run(
            subscriptions._fetch_subscription_page(
                server, "subscriptionsActiveEP", "active", 0, strict=True
            )
        )

    assert asyncio.run(
        subscriptions._fetch_subscription_page(
            server, "subscriptionsActiveEP", "active", 0, strict=False
        )
    ) == ([], False, 0)


@pytest.mark.parametrize(
    "payload",
    [{"list": "bad", "hasMore": True}, {"list": 123, "hasMore": False}, ["not-a-dict"]],
    ids=["string-list", "int-list", "non-dict"],
)
def test_malformed_list_in_scrape_list_members(payload):
    import ofscraper.data.api.subscriptions.lists as lists

    server = OverlappingOffsetServer({0: payload})

    async def _collect(strict):
        out = []
        async for batch in lists.scrape_list_members(
            server, {"id": 1, "name": "vip"}, strict=strict
        ):
            out.extend(batch)
        return out

    with pytest.raises(RuntimeError, match="unexpected response format"):
        asyncio.run(_collect(strict=True))

    assert asyncio.run(_collect(strict=False)) == []


def test_null_list_in_scrape_list_members_is_empty():
    import ofscraper.data.api.subscriptions.lists as lists

    server = OverlappingOffsetServer({0: {"list": None, "hasMore": False}})

    async def _collect():
        out = []
        async for batch in lists.scrape_list_members(
            server, {"id": 1, "name": "vip"}, strict=True
        ):
            out.extend(batch)
        return out

    assert asyncio.run(_collect()) == []
