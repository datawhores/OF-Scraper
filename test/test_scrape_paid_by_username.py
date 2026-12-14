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
