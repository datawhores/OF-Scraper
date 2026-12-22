"""-fi / -fl pick how --username creators are found (#684).

The mode check compared against a misspelt "indvidual", so -fi was ignored
and the subscription counts decided instead.
"""

import asyncio
from types import SimpleNamespace

import pytest

import ofscraper.data.models.utils.retriver as retriver
from ofscraper.utils.args.parse.commands.main import program


def _parse(args):
    params, _ = program.main(args=args, standalone_mode=False, prog_name="OF-Scraper")
    return params


@pytest.mark.parametrize(
    "args, expected",
    [(["-fi"], "individual"), (["-fl"], "list"), ([], None)],
    ids=["fi", "fl", "neither"],
)
def test_flags_set_username_search(args, expected):
    assert _parse(args)["username_search"] == expected


def _run(monkeypatch, usernames, count, username_search):
    used = []

    async def individual():
        used.append("individual")
        return []

    async def via_list(_count):
        used.append("list")
        return []

    monkeypatch.setattr(retriver.sites, "is_fansly", lambda: False)
    monkeypatch.setattr(retriver, "get_sub_count", lambda: count)
    monkeypatch.setattr(retriver, "get_via_individual", individual)
    monkeypatch.setattr(retriver, "get_via_list", via_list)
    monkeypatch.setattr(
        retriver.settings,
        "get_settings",
        lambda: SimpleNamespace(
            anon=False, usernames=usernames, username_search=username_search
        ),
    )
    asyncio.run(retriver.get_models())
    return used


# 3 names, 12 subscriptions: the count rule picks list
FEW_SUBS = [10, 2]
# 1 name, 120 subscriptions: the count rule picks individual
MANY_SUBS = [100, 20]


def test_fi_uses_individual_when_counts_pick_list(monkeypatch):
    names = ["a", "b", "c"]
    assert _run(monkeypatch, names, FEW_SUBS, "individual") == ["individual"]


def test_fl_uses_list_when_counts_pick_individual(monkeypatch):
    assert _run(monkeypatch, ["a"], MANY_SUBS, "list") == ["list"]


@pytest.mark.parametrize(
    "names, count, expected",
    [
        (["a", "b", "c"], FEW_SUBS, ["list"]),
        (["a"], MANY_SUBS, ["individual"]),
    ],
    ids=["counts-pick-list", "counts-pick-individual"],
)
def test_neither_flag_counts_decide(monkeypatch, names, count, expected):
    assert _run(monkeypatch, names, count, None) == expected


@pytest.mark.parametrize("count, mode", [(11, None), (12, None), (11, "individual"), (12, "list")])
def test_exclusions_apply_to_both_lookup_methods(monkeypatch, count, mode):
    from contextlib import asynccontextmanager, nullcontext
    from unittest.mock import AsyncMock, Mock

    from ofscraper.data.api.subscriptions import lists
    from ofscraper.utils.args.main import AutoDotDict

    options = AutoDotDict(
        anon=False, usernames=["11"], blacklist=["omit"], username_search=mode
    )
    creator = {"id": 11, "username": "a creator"}
    monkeypatch.setattr(retriver.settings, "get_settings", lambda: options)
    monkeypatch.setattr(retriver.sites, "is_fansly", lambda: False)
    monkeypatch.setattr(retriver, "get_sub_count", lambda: (count, 0))
    monkeypatch.setattr(retriver.console, "get_shared_console", Mock())
    monkeypatch.setattr(retriver.activity, "update_task", Mock())
    monkeypatch.setattr(retriver.subscriptions, "get_subscriptions", AsyncMock(return_value=[creator]))
    monkeypatch.setattr(retriver.individual, "get_subscription", AsyncMock(return_value=[creator]))
    monkeypatch.setattr(lists, "get_otherlist", AsyncMock(return_value=[]))
    monkeypatch.setattr(lists.progress_utils, "setup_live", lambda *_: nullcontext())
    monkeypatch.setattr(lists.progress_updater, "userlist", Mock())
    names = AsyncMock(return_value=[{"id": 3, "name": "Omit"}])
    monkeypatch.setattr(lists, "get_lists", names)

    class Pages:
        @asynccontextmanager
        async def aget_subscription_session(self, **kwargs):
            yield self

        @asynccontextmanager
        async def requests_async(self, url):
            status, body = self.replies.pop(0)
            yield SimpleNamespace(status=status, json_=AsyncMock(return_value=body))

    pages = Pages()
    monkeypatch.setattr(lists.manager, "Manager", SimpleNamespace(session=pages))
    pages.replies = [(200, {"list": [creator], "hasMore": False})]
    assert asyncio.run(retriver.get_models()) == []
    names.assert_awaited_once_with(strict=True)

    pages.replies = [(200, {"list": [{"id": 22}], "hasMore": True}), (503, {})]
    with pytest.raises(RuntimeError, match="503"):
        asyncio.run(retriver.get_models())


def test_anon_skips_the_exclusion_lists(monkeypatch):
    from unittest.mock import AsyncMock

    from ofscraper.data.api.subscriptions import lists
    from ofscraper.utils.args.main import AutoDotDict

    # reading a list needs a login --anon doesn't have
    monkeypatch.setattr(retriver.settings, "get_settings", lambda: AutoDotDict(anon=True, blacklist=["omit"]))
    blacklist = AsyncMock(side_effect=AssertionError("lists read under --anon"))
    monkeypatch.setattr(lists, "get_blacklist", blacklist)
    found = [SimpleNamespace(id=11)]
    assert asyncio.run(retriver._exclude_list_members(found)) == found


def test_a_missing_list_is_named_and_unnamed_lists_are_skipped(monkeypatch):
    from unittest.mock import AsyncMock

    from ofscraper.data.api.subscriptions import lists

    monkeypatch.setattr(lists, "get_lists", AsyncMock(return_value=[{"id": 3, "name": None}]))
    with pytest.raises(RuntimeError, match="omit"):
        asyncio.run(lists.members_for_names(["omit"], require_all=True))


@pytest.mark.parametrize("flag, dest", [("--user-list", "userlist"), ("--black-list", "blacklist")])
def test_a_list_name_can_hold_a_space(flag, dest):
    assert sorted(_parse([flag, "My List, Other"])[dest]) == ["my list", "other"]
