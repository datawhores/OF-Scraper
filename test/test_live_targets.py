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
