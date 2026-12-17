"""--scrape-paid with --username reads only those creators' purchases (#941)."""

import asyncio
import logging
from types import SimpleNamespace

import pytest

import ofscraper.data.api.paid as paid
import ofscraper.utils.settings as settings
from test.test_scrape_paid_excluded_username import _names, paid_run  # noqa: F401


def _with_usernames(monkeypatch, usernames):
    monkeypatch.setattr(
        settings,
        "get_settings",
        lambda: SimpleNamespace(usernames=usernames, cached_disabled=True),
    )


@pytest.mark.parametrize(
    "usernames, expected",
    [
        (None, None),
        ([], None),
        (["ALL"], None),
        (["alice", "ALL"], None),
        ("ALL", None),
        (["alice"], ["alice"]),
        (["alice", " bob ", "alice", ""], ["alice", "bob"]),
        ("alice", ["alice"]),
    ],
)
def test_paid_usernames(monkeypatch, usernames, expected):
    _with_usernames(monkeypatch, usernames)
    assert paid.paid_usernames() == expected


def test_settings_without_usernames_mean_every_creator(monkeypatch):
    monkeypatch.setattr(settings, "get_settings", lambda: SimpleNamespace())
    assert paid.paid_usernames() is None


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(paid, "trace_progress_log", lambda *a, **k: None)
    monkeypatch.setattr(paid, "trace_log_raw", lambda *a, **k: None)
    warnings = []

    class Capture(logging.Handler):
        def emit(self, record):
            if record.levelno == logging.WARNING:
                warnings.append(record.getMessage())

    handler = Capture()
    paid.log.addHandler(handler)
    yield warnings
    paid.log.removeHandler(handler)


def _fake_scrape_paid(monkeypatch, purchases):
    asked = []

    async def scrape(c, username, offset=0):
        asked.append(username)
        for page in purchases.get(username, []):
            yield page

    monkeypatch.setattr(paid, "scrape_paid", scrape)
    return asked


def test_each_named_creator_is_read_and_merged(monkeypatch, quiet):
    asked = _fake_scrape_paid(
        monkeypatch,
        {
            "alice": [[{"id": 1, "author": {"id": 11}}], [{"id": 2, "author": {"id": 11}}]],
            "bob": [[{"id": 3, "fromUser": {"id": 22}}]],
        },
    )
    output = asyncio.run(paid.process_tasks_by_username(object(), ["alice", "bob"]))

    assert sorted(asked) == ["alice", "bob"]
    assert sorted(item["id"] for item in output) == [1, 2, 3]
    assert paid.create_all_paid_dict(output).keys() == {"11", "22"}
    assert quiet == []


def test_a_name_with_no_purchases_is_reported(monkeypatch, quiet):
    _fake_scrape_paid(monkeypatch, {"alice": [[{"id": 1, "author": {"id": 11}}]]})
    output = asyncio.run(paid.process_tasks_by_username(object(), ["alice", "nobody"]))

    assert [item["id"] for item in output] == [1]
    assert quiet == ["No purchases found from nobody"]


def test_get_all_paid_posts_skips_the_full_scan_when_names_are_given(monkeypatch, quiet):
    import contextlib

    _with_usernames(monkeypatch, ["alice"])
    _fake_scrape_paid(monkeypatch, {"alice": [[{"id": 1, "author": {"id": 11}}]]})
    _authors(monkeypatch, AUTHORS)

    async def no_full_scan(c):
        pytest.fail("--username must not scan every purchase")

    @contextlib.asynccontextmanager
    async def session(**kwargs):
        yield object()

    monkeypatch.setattr(paid, "create_tasks_scrape_paid", no_full_scan)
    monkeypatch.setattr(
        paid,
        "manager",
        SimpleNamespace(Manager=SimpleNamespace(session=SimpleNamespace(aget_ofsession=session))),
    )

    assert paid.get_all_paid_posts() == {"11": [{"id": 1, "author": {"id": 11}}]}


def test_get_all_paid_posts_scans_everything_without_names(monkeypatch, quiet):
    import contextlib

    _with_usernames(monkeypatch, ["ALL"])
    scanned = []

    async def full_scan(c):
        scanned.append(True)
        return []

    async def merged(tasks):
        return [{"id": 1, "author": {"id": 11}}]

    @contextlib.asynccontextmanager
    async def session(**kwargs):
        yield object()

    monkeypatch.setattr(paid, "create_tasks_scrape_paid", full_scan)
    monkeypatch.setattr(paid, "process_tasks_all_paid", merged)
    monkeypatch.setattr(
        paid,
        "manager",
        SimpleNamespace(Manager=SimpleNamespace(session=SimpleNamespace(aget_ofsession=session))),
    )

    assert paid.get_all_paid_posts() == {"11": [{"id": 1, "author": {"id": 11}}]}
    assert scanned == [True]


@pytest.mark.parametrize(
    "usernames, expected",
    [
        # by username, in any case, and by account id
        (["alice", "BOB"], ["Alice", "bob"]),
        (["3"], ["Carol"]),
        # a deleted creator, by the name an earlier run recorded
        (["dave"], ["dave"]),
        (None, ["Alice", "bob", "Carol", "dave", "modeldeleted_5"]),
    ],
)
def test_only_the_named_creators_are_processed(paid_run, monkeypatch, usernames, expected):  # noqa: F811
    real = paid.paid_usernames
    monkeypatch.setattr(
        paid,
        "paid_usernames",
        lambda: real() if usernames is None else [u.lower() for u in usernames],
    )
    yielded, _, _ = paid_run(())
    assert _names(yielded) == expected


# --- the creators bought from (OnlyFans' Purchased page list) ---

AUTHORS = [
    {"id": 11, "username": "alice", "name": "Alice Example"},
    {"id": 22, "username": "bobby_b", "name": "Bob"},
    {"id": 33, "username": "", "name": "Someone", "isDeleted": True},
]


def test_names_match_by_username_in_any_case_and_by_account_id():
    matched, missing = paid.match_paid_authors(["ALICE", "22", "alice", "carol"], AUTHORS)
    assert [a["id"] for a in matched] == [11, 22]
    assert missing == ["carol"]


@pytest.mark.parametrize(
    "name, expected",
    [
        ("bobby", ["Bob (bobby_b)"]),  # part of a username
        ("alicee", ["Alice Example (alice)"]),  # a typo
        ("someone", ["Someone (account 33)"]),  # a deleted account's display name
        ("zzz", []),
    ],
)
def test_close_matches_are_suggested(name, expected):
    assert paid.close_paid_authors(name, AUTHORS) == expected


def _authors(monkeypatch, authors):
    async def scrape(c):
        return authors

    monkeypatch.setattr(paid, "scrape_paid_authors", scrape)


def test_matched_names_are_queried_by_their_username(monkeypatch, quiet):
    _authors(monkeypatch, AUTHORS)
    queries, ids = asyncio.run(paid.paid_queries(object(), ["ALICE", "22"]))
    assert queries == ["alice", "bobby_b"]
    assert ids == {"11", "22"}
    assert quiet == []


def test_an_unknown_name_is_not_asked_for_and_gets_suggestions(monkeypatch, quiet):
    _authors(monkeypatch, AUTHORS)
    queries, ids = asyncio.run(paid.paid_queries(object(), ["alice", "alicee", "zzz"]))
    assert (queries, ids) == (["alice"], {"11"})
    assert quiet == [
        "alicee isn't a creator you bought anything from; did you mean Alice Example (alice)? "
        "A deleted account can be given by its account id.",
        "zzz isn't a creator you bought anything from. "
        "A deleted account can be given by its account id.",
    ]


def test_no_known_name_reads_nothing(monkeypatch, quiet):
    _authors(monkeypatch, AUTHORS)
    assert asyncio.run(paid.paid_queries(object(), ["zzz"])) == ([], set())
    assert quiet[-1] == "None of the --username names is a creator you bought anything from"


def test_a_deleted_account_falls_back_to_the_full_scan(monkeypatch, quiet):
    _authors(monkeypatch, AUTHORS)
    assert asyncio.run(paid.paid_queries(object(), ["alice", "33"])) == (None, {"11", "33"})


def test_without_the_list_each_name_is_asked_for(monkeypatch, quiet):
    _authors(monkeypatch, None)
    assert asyncio.run(paid.paid_queries(object(), ["alice", "zzz"])) == (["alice", "zzz"], None)


def _client(pages):
    """A client whose requests answer the creator list's pages by offset."""
    import contextlib

    asked = []

    class Response:
        def __init__(self, status, data):
            self.status, self._data = status, data

        async def json_(self):
            return self._data

    class Client:
        @contextlib.asynccontextmanager
        async def requests_async(self, url=None, **kwargs):
            asked.append(url)
            offset = int(url.rsplit("offset=", 1)[1])
            status, data = pages[offset]
            yield Response(status, data)

    return Client(), asked


@pytest.fixture
def no_progress(monkeypatch):
    import ofscraper.data.api.common.offset_pages as offset_pages

    monkeypatch.setattr(
        offset_pages.progress_utils,
        "api",
        SimpleNamespace(add_job_task=lambda *a, **k: 0, remove_job_task=lambda *a, **k: None),
    )


def test_the_creator_list_is_read_page_by_page(no_progress, quiet):
    c, asked = _client(
        {
            0: (200, {"list": AUTHORS[:2], "hasMore": True, "nextOffset": 2}),
            2: (200, {"list": AUTHORS[2:], "hasMore": False, "nextOffset": 3}),
        }
    )
    assert asyncio.run(paid.scrape_paid_authors(c)) == AUTHORS
    assert [u.rsplit("/", 1)[1] for u in asked] == [
        "users?format=infinite&limit=10&offset=0",
        "users?format=infinite&limit=10&offset=2",
    ]


def test_a_failed_creator_list_means_none(no_progress, quiet, monkeypatch):
    monkeypatch.setattr(paid.log, "traceback_", lambda *a, **k: None, raising=False)
    c, _ = _client({0: (403, {})})
    assert asyncio.run(paid.scrape_paid_authors(c)) is None
    assert quiet == ["Couldn't read the creators you bought from (HTTP 403)"]


def test_get_all_paid_posts_reads_nothing_when_no_name_matches(monkeypatch, quiet):
    import contextlib

    _with_usernames(monkeypatch, ["zzz"])
    _authors(monkeypatch, AUTHORS)

    async def no_full_scan(c):
        pytest.fail("no name matched: nothing is to be read")

    async def no_by_name(c, names):
        pytest.fail("no name matched: nothing is to be read")

    @contextlib.asynccontextmanager
    async def session(**kwargs):
        yield object()

    monkeypatch.setattr(paid, "create_tasks_scrape_paid", no_full_scan)
    monkeypatch.setattr(paid, "process_tasks_by_username", no_by_name)
    monkeypatch.setattr(
        paid,
        "manager",
        SimpleNamespace(Manager=SimpleNamespace(session=SimpleNamespace(aget_ofsession=session))),
    )

    assert paid.get_all_paid_posts() == {}


# --- --list-paid-creators ---


def test_the_creator_table_lists_each_creator():
    from rich.console import Console

    console = Console(width=200, record=True)
    console.print(paid.paid_authors_table(
        [
            {"id": 22, "username": "bobby_b", "name": "Bob", "postPurchasesCount": 3, "messagePurchasesCount": 1},
            {"id": 33, "username": "", "name": "[gone]", "isDeleted": True, "messagePurchasesCount": 2},
            {"id": 11, "username": "alice", "name": "Alice Example"},
        ]
    ))
    rows = [line for line in console.export_text().splitlines() if "│" in line and "Username" not in line]
    cells = [[c.strip() for c in row.split("│")[1:-1]] for row in rows]
    assert cells == [
        ["(deleted account)", "33", "[gone]", "0", "2"],
        ["alice", "11", "Alice Example", "0", "0"],
        ["bobby_b", "22", "Bob", "3", "1"],
    ]


@pytest.fixture
def lister(monkeypatch):
    import ofscraper.commands.scraper.scraper as scraper

    printed, auth = [], []
    monkeypatch.setattr(scraper, "check_auth", lambda: auth.append(True))
    monkeypatch.setattr(
        scraper.console,
        "get_console",
        lambda: SimpleNamespace(print=lambda table: printed.append(table)),
    )
    monkeypatch.setattr(scraper.sites, "supports_scrape_paid", lambda: True)
    return scraper, printed, auth


def test_list_paid_creators_prints_the_table_and_runs_nothing_else(lister, monkeypatch):
    scraper, printed, auth = lister
    monkeypatch.setattr(paid, "get_paid_authors", lambda: AUTHORS)
    monkeypatch.setattr(
        scraper.settings,
        "get_args",
        lambda: SimpleNamespace(list_paid_creators=True, daemon=False, actions=[], scrape_paid=False),
    )
    monkeypatch.setattr(scraper, "process_prompts", lambda: pytest.fail("no menu"))
    monkeypatch.setattr(scraper, "process_selected_areas", lambda: pytest.fail("no scraping"))

    scraper.scrapper()

    assert auth == [True]
    assert len(printed) == 1 and printed[0].row_count == 3


@pytest.mark.parametrize(
    "no_rich, output_level",
    [(True, "NORMAL"), (False, "LOW"), (False, "PROMPT"), (False, "NORMAL")],
)
def test_list_paid_creators_prints_with_low_output(monkeypatch, capsys, no_rich, output_level):
    # the table is the command's whole output: --no-rich and a low --output
    # quiet the shared console, and must not hide it
    import ofscraper.commands.scraper.scraper as scraper

    # fresh consoles: an earlier test can leave the cached shared console quiet
    monkeypatch.setattr(scraper.console, "shared_console", None)
    monkeypatch.setattr(scraper.console, "other_console", None)
    monkeypatch.setattr(scraper, "check_auth", lambda: None)
    monkeypatch.setattr(scraper.sites, "supports_scrape_paid", lambda: True)
    monkeypatch.setattr(paid, "get_paid_authors", lambda: AUTHORS)
    monkeypatch.setattr(
        settings,
        "get_args",
        lambda: SimpleNamespace(no_rich=no_rich, output_level=output_level),
    )

    scraper.list_paid_creators()

    out = capsys.readouterr().out
    assert "Creators you bought from (3)" in out
    assert "bobby_b" in out


def test_list_paid_creators_fails_when_the_list_cant_be_read(lister, monkeypatch):
    scraper, printed, _ = lister
    monkeypatch.setattr(paid, "get_paid_authors", lambda: None)
    with pytest.raises(SystemExit) as exc:
        scraper.list_paid_creators()
    assert exc.value.code == scraper.exit_status.ERROR
    assert printed == []


def test_list_paid_creators_is_for_onlyfans(lister, monkeypatch):
    scraper, printed, auth = lister
    monkeypatch.setattr(scraper.sites, "supports_scrape_paid", lambda: False)
    with pytest.raises(SystemExit) as exc:
        scraper.list_paid_creators()
    assert exc.value.code == scraper.exit_status.USAGE
    assert auth == [] and printed == []


# --- review follow-ups ---


def _session(monkeypatch):
    import contextlib

    @contextlib.asynccontextmanager
    async def session(**kwargs):
        yield object()

    monkeypatch.setattr(
        paid,
        "manager",
        SimpleNamespace(Manager=SimpleNamespace(session=SimpleNamespace(aget_ofsession=session))),
    )


def test_matched_creators_are_kept_by_account_id(monkeypatch, quiet):
    # the creator filter returned an extra creator: only the matched one is kept
    _with_usernames(monkeypatch, ["alice"])
    _authors(monkeypatch, AUTHORS)
    _fake_scrape_paid(
        monkeypatch,
        {"alice": [[{"id": 1, "author": {"id": 11}}, {"id": 2, "author": {"id": 99}}]]},
    )
    _session(monkeypatch)

    result = paid.get_all_paid_posts()

    assert result == {"11": [{"id": 1, "author": {"id": 11}}]}
    assert result.matched is True


def test_a_deleted_account_is_kept_by_account_id_from_the_full_scan(monkeypatch, quiet):
    _with_usernames(monkeypatch, ["33"])
    _authors(monkeypatch, AUTHORS)
    _session(monkeypatch)

    async def full_scan(c):
        return []

    async def merged(tasks):
        return [{"id": 1, "author": {"id": 33}}, {"id": 2, "author": {"id": 11}}]

    monkeypatch.setattr(paid, "create_tasks_scrape_paid", full_scan)
    monkeypatch.setattr(paid, "process_tasks_all_paid", merged)

    result = paid.get_all_paid_posts()

    assert result == {"33": [{"id": 1, "author": {"id": 33}}]}
    assert result.matched is True


def test_without_the_list_creators_are_matched_by_name_later(monkeypatch, quiet):
    _with_usernames(monkeypatch, ["alice"])
    _authors(monkeypatch, None)
    _fake_scrape_paid(monkeypatch, {"alice": [[{"id": 1, "author": {"id": 11}}]]})
    _session(monkeypatch)

    result = paid.get_all_paid_posts()

    assert result == {"11": [{"id": 1, "author": {"id": 11}}]}
    assert getattr(result, "matched", False) is False


def test_a_matched_creator_isnt_dropped_when_its_profile_lookup_fails(paid_run, monkeypatch):  # noqa: F811
    # matched by account id: the name the profile lookup gives (here the
    # deleted placeholder) doesn't matter
    import ofscraper.data.posts.post as post

    async def matched_content():
        return paid.PaidByCreator({4: [{"id": 4}], 5: [{"id": 5}]}, matched=True)

    monkeypatch.setattr(paid, "paid_usernames", lambda: ["alice"])
    monkeypatch.setattr(post.paid, "get_all_paid_posts", matched_content)

    yielded, _, _ = paid_run(())

    assert sorted(value["model_id"] for _, value, _ in yielded) == [4, 5]


def test_the_creator_list_has_each_account_once(monkeypatch, quiet):
    # pages that overlap: the second page repeats a creator
    async def overlapping(c, end, url, task_name, offset=0, **kwargs):
        yield AUTHORS[:2]
        yield AUTHORS[1:]

    monkeypatch.setattr(paid, "offset_paginate", overlapping)

    authors = asyncio.run(paid.scrape_paid_authors(object()))

    assert [a["id"] for a in authors] == [11, 22, 33]


# --- second review ---


@pytest.mark.parametrize(
    "usernames, expected",
    [
        (["alice", "all"], ["alice", "all"]),  # a creator named "all"
        (["all"], ["all"]),
    ],
)
def test_only_capital_all_means_every_creator(monkeypatch, usernames, expected):
    _with_usernames(monkeypatch, usernames)
    assert paid.paid_usernames() == expected


@pytest.mark.parametrize(
    "authors",
    [
        # either order in the response
        [{"id": 42, "username": "alice"}, {"id": 7, "username": "42"}],
        [{"id": 7, "username": "42"}, {"id": 42, "username": "alice"}],
    ],
)
def test_a_number_is_an_account_id_before_a_username(authors):
    matched, missing = paid.match_paid_authors(["42"], authors)
    assert [a["id"] for a in matched] == [42]
    assert missing == []


def test_a_number_that_is_no_account_id_can_still_be_a_username():
    matched, _ = paid.match_paid_authors(["42"], [{"id": 7, "username": "42"}])
    assert [a["id"] for a in matched] == [7]


@pytest.mark.parametrize(
    "page",
    [{}, {"error": {"code": 0, "message": "something"}}, {"list": None}, {"list": {"a": 1}}],
)
def test_a_page_without_a_list_is_a_failed_read(no_progress, quiet, monkeypatch, page):
    monkeypatch.setattr(paid.log, "traceback_", lambda *a, **k: None, raising=False)
    import ofscraper.data.api.common.offset_pages as offset_pages

    monkeypatch.setattr(offset_pages.log, "traceback_", lambda *a, **k: None, raising=False)
    c, _ = _client({0: (200, page)})
    assert asyncio.run(paid.scrape_paid_authors(c)) is None
    assert quiet == [
        "Couldn't read the creators you bought from "
        "(ValueError: creator list page without a list)"
    ]


def test_an_empty_list_is_an_empty_list(no_progress, quiet):
    c, _ = _client({0: (200, {"list": [], "hasMore": False})})
    assert asyncio.run(paid.scrape_paid_authors(c)) == []
    assert quiet == []
