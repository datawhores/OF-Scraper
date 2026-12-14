from types import SimpleNamespace
from unittest.mock import patch

import ofscraper.sites.onlyfans.live as of_live
import ofscraper.utils.live.runtime as runtime


def test_normalize_target_names():
    assert runtime.normalize_target_names([" @Alice ", "bob", "ALL", "", "@alice"]) == [
        "alice",
        "bob",
    ]
    assert runtime.normalize_target_names("@Solo") == ["solo"]
    assert runtime.normalize_target_names(None) == []


def test_merge_targets_preserves_looked_up_as_on_subscribed_creator():
    subs = [{"accountId": 42, "username": "newname"}]
    explicit = [{"accountId": "42", "username": "newname", "looked_up_as": ["oldname"]}]

    merged = runtime.merge_targets(subs, explicit)

    assert len(merged) == 1
    assert merged[0]["accountId"] == 42
    assert merged[0]["username"] == "newname"
    assert merged[0]["looked_up_as"] == ["oldname"]


def test_merge_targets_excludes_by_username_id_or_alias():
    targets = [
        {"accountId": "1", "username": "keepme"},
        {"accountId": "2", "username": "dropname"},
        {"accountId": "3", "username": "renamed", "looked_up_as": ["oldalias"]},
        {"accountId": "4", "username": "dropbyid"},
    ]

    merged = runtime.merge_targets(targets, excluded=["@dropname", "@oldalias", "4"])

    assert [t["username"] for t in merged] == ["keepme"]


def test_merge_targets_omits_account_id_when_missing():
    merged = runtime.merge_targets(
        [{"username": "MixedCase"}],
        [{"username": "mixedcase", "explicit": True}],
    )
    assert len(merged) == 1
    assert "accountId" not in merged[0]
    assert merged[0]["username"] == "MixedCase"
    assert merged[0]["explicit"] is True


def test_emit_targets_emits_live_poll_event():
    with patch("ofscraper.utils.live.runtime.events.emit_sync") as mock_emit:
        result = runtime.emit_targets(
            "fansly",
            [{"accountId": "10", "username": "offline_followed"}],
            [{"accountId": "10", "username": "offline_followed", "looked_up_as": ["prev"]}],
        )

    assert result == [
        {"accountId": "10", "username": "offline_followed", "looked_up_as": ["prev"]}
    ]
    mock_emit.assert_called_once_with(
        "live_poll", state="targets", site="fansly", targets=result
    )


def test_onlyfans_all_subscriptions_includes_offline_creators():
    pages = [
        [
            {"id": 1, "username": "live_user", "hasStream": True},
            {"id": 2, "username": "offline_user", "hasStream": False},
            {"id": None, "username": "NoIdUser", "hasStream": False},
        ]
    ]
    assert of_live.all_subscriptions(pages) == [
        {"accountId": 1, "username": "live_user"},
        {"accountId": 2, "username": "offline_user"},
        {"accountId": None, "username": "NoIdUser"},
    ]


def test_merge_targets_excludes_a_creator_whose_alias_is_in_a_later_group():
    # the subscription row has no alias; the -u lookup that carries it comes later
    subs = [{"accountId": 5, "username": "newname"}]
    explicit = [{"accountId": "5", "username": "newname", "looked_up_as": ["oldname"]}]

    assert runtime.merge_targets(subs, explicit, excluded=["oldname"]) == []


def test_effective_scope_cleans_excluded_names_like_usernames():
    # no watcher override: the excluded names come straight from the options
    scope = runtime.LiveWatcher.effective_scope(
        SimpleNamespace(), {"usernames": None, "excluded": [" @Alice "]}
    )
    excluded = scope[3]
    online = [{"accountId": "1", "username": "alice"}, {"accountId": "2", "username": "bob"}]

    assert [s["username"] for s in runtime.select_streams(online, None, excluded)] == ["bob"]


def test_onlyfans_subscription_without_id_is_one_row_live_or_not():
    pages = [[{"id": None, "username": "NoIdUser", "hasStream": True}]]

    merged = runtime.merge_targets(
        of_live.all_subscriptions(pages), of_live.live_subscriptions(pages)
    )

    assert len(merged) == 1


def test_onlyfans_target_without_account_id_does_not_break_the_poll(monkeypatch):
    import asyncio

    import ofscraper.utils.settings as settings

    stub = SimpleNamespace(
        usernames=["creator_a"], excluded_username=None, username_search="individual",
        live_watch=True, live=False, refresh_users=False, userlist=None, blacklist=None,
    )
    monkeypatch.setattr(settings, "get_settings", lambda: stub)
    monkeypatch.setattr(of_live.shared, "has_custom_user_filters", lambda s: False)

    async def fake_update_targets(c, cache, *args, **kwargs):
        cache["targets"] = {"creator_a": {"accountId": None, "username": "creator_a"}}
        return set()

    monkeypatch.setattr(of_live, "_update_targets", fake_update_targets)
    token = of_live._TARGET_CACHE.set({})
    try:
        assert asyncio.run(of_live.get_online_streams(object())) == []
    finally:
        of_live._TARGET_CACHE.reset(token)
