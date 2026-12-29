"""The highlight count log, the current price fallback, args after a failed
fetch or menu action, reset filters re-fetching, and each response's JSON
read once."""

import asyncio
import contextlib
import logging
from types import SimpleNamespace

import pytest

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.commands.scraper.actions.like.like as like
import ofscraper.data.api.highlights as highlights
import ofscraper.data.api.profile as profile
import ofscraper.managers.model as model
import ofscraper.utils.args.mutators.user as user_mutators
import ofscraper.utils.settings as settings
from ofscraper.classes.of.models import Model

# ------------------------------------------------------------ highlights


def test_highlight_final_count_is_a_number(monkeypatch, caplog):
    async def pages(*args, **kwargs):
        return [{"id": 1}, {"id": 2}]

    monkeypatch.setattr(highlights, "collect_pages", pages)
    monkeypatch.setattr(highlights, "trace_log_raw", lambda *a, **k: None)
    with caplog.at_level(logging.DEBUG, logger="shared"):
        asyncio.run(highlights.process_task_highlights([]))
    assert "Final count[/bold]: 2 post(s)" in caplog.text


# ------------------------------------------------------------ current price


def test_current_price_falls_back_when_the_api_gives_none():
    creator = Model({"username": "creator_a", "id": 1, "subscribePrice": 5})
    assert creator.sub_price is None
    assert creator.final_current_price == 5


# ------------------------------------------------------------ args


@pytest.fixture
def args(monkeypatch):
    state = {"args": SimpleNamespace(usernames=["kept"], userlist=[], blacklist=[])}
    updates = []

    def get_args(copy=False):
        current = state["args"]
        return SimpleNamespace(**vars(current)) if copy else current

    def update_args(new):
        updates.append(new)
        state["args"] = new

    monkeypatch.setattr(settings, "get_args", get_args)
    monkeypatch.setattr(settings, "update_args", update_args)
    return SimpleNamespace(state=state, updates=updates)


def test_add_models_restores_usernames_when_the_fetch_fails(monkeypatch, args):
    async def fail():
        raise RuntimeError("network down")

    monkeypatch.setattr(model.retriver, "get_models", fail)
    mm = model.ModelManager()
    with pytest.raises(RuntimeError):
        mm.add_models(["creator_a"], "download")
    assert args.state["args"].usernames == ["kept"]


def _menu(monkeypatch, choices):
    choices = iter(choices)
    monkeypatch.setattr(model.prompts, "decide_filters_menu", lambda: next(choices))
    printed = SimpleNamespace(print=lambda *a, **k: None)
    monkeypatch.setattr(model.console, "get_console", lambda: printed)
    mm = model.ModelManager()
    monkeypatch.setattr(mm, "_print_filter_settings", lambda: None)
    return mm


def test_a_failed_menu_action_commits_nothing(monkeypatch, args):
    def broken_prompt(new_args):
        new_args.usernames = ["half-done"]
        raise ValueError("bad answer")

    monkeypatch.setattr(model.prompts, "modify_sort_prompt", broken_prompt)
    _menu(monkeypatch, ["sort", "model_list"]).setfilter()
    assert args.updates == []
    assert args.state["args"].usernames == ["kept"]


def test_reset_filters_refetches_when_it_clears_the_lists(monkeypatch, args):
    args.state["args"].userlist = ["vip"]
    # as in a run, the args reset reads are the live ones
    monkeypatch.setattr(user_mutators.read_args, "retriveArgs", lambda: args.state["args"])
    mm = _menu(monkeypatch, ["reset_filters", "model_list"])
    fetches = []
    monkeypatch.setattr(mm, "_fetch_all_subs", lambda **k: fetches.append(k))
    mm.setfilter()
    assert args.state["args"].userlist == []
    assert fetches == [{"force_refetch": True, "reset": True}]


def test_a_menu_error_before_the_copy_is_reported_not_raised(monkeypatch, args):
    def get_args(copy=False):
        if copy:
            raise RuntimeError("no settings")
        return args.state["args"]

    monkeypatch.setattr(settings, "get_args", get_args)
    # used to raise UnboundLocalError for new_args
    _menu(monkeypatch, ["sort", "model_list"]).setfilter()
    assert args.updates == []


# ------------------------------------------------------------ JSON read once


class Response:
    status = 200

    def __init__(self, data):
        self.data = data
        self.reads = 0

    def _read(self):
        self.reads += 1
        return self.data

    def json(self):
        return self._read()

    def json_(self):
        return self._read()


class AsyncResponse(Response):
    async def json_(self):
        return self._read()


class Session:
    def __init__(self, response):
        self.response = response

    @contextlib.contextmanager
    def requests(self, *args, **kwargs):
        yield self.response

    @contextlib.asynccontextmanager
    async def requests_async(self, *args, **kwargs):
        yield self.response


@pytest.fixture
def no_profile_cache(monkeypatch):
    monkeypatch.setattr(profile.cache, "get", lambda *a, **k: None)
    monkeypatch.setattr(profile.cache, "set", lambda *a, **k: None)
    quiet = lambda *a, **k: None  # noqa: E731
    monkeypatch.setattr(
        profile, "log", SimpleNamespace(trace=quiet, debug=quiet, info=quiet, traceback_=quiet)
    )


def test_profile_reads_the_json_once(no_profile_cache):
    r = Response({"username": "creator_a"})
    assert profile.scrape_profile_helper(Session(r), "creator_a") == {"username": "creator_a"}
    assert r.reads == 1


def test_profile_async_reads_the_json_once(no_profile_cache):
    r = AsyncResponse({"username": "creator_a"})
    data = asyncio.run(profile.scrape_profile_helper_async(Session(r), "creator_a"))
    assert data == {"username": "creator_a"}
    assert r.reads == 1


def test_like_reads_the_json_once():
    r = Response({"isFavorite": True, "id": 9})
    assert like._like_request(Session(r), 9, 1) == (True, 9)
    assert r.reads == 1
