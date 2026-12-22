"""Unit tests for the yes/no model filters (flags, subtype) and model sorting."""

from types import SimpleNamespace

import pytest

import ofscraper.filters.models.flags as flags
import ofscraper.filters.models.sort as sort
import ofscraper.filters.models.subtype as subtype
import ofscraper.utils.settings as settings
from ofscraper.classes.of.models import Model
from ofscraper.utils.args.parse.arguments.user_sort import sort_by_option


class _Settings(SimpleNamespace):
    def __getattr__(self, name):
        return None


def _patch_settings(monkeypatch, **overrides):
    monkeypatch.setattr(settings, "get_settings", lambda: _Settings(**overrides))


def _names(models):
    return [m.name for m in models]


@pytest.mark.parametrize(
    "setting, attr",
    [
        ("promo", "lowest_promo_claim"),
        ("all_promo", "lowest_promo_all"),
        ("last_seen", "last_seen"),
    ],
)
def test_presence_flags(monkeypatch, setting, attr):
    models = [
        SimpleNamespace(name="has", **{attr: 0}),
        SimpleNamespace(name="missing", **{attr: None}),
    ]
    _patch_settings(monkeypatch, **{setting: True})
    assert _names(flags.promoFilterHelper(models)) == ["has"]
    _patch_settings(monkeypatch, **{setting: False})
    assert _names(flags.promoFilterHelper(models)) == ["missing"]
    _patch_settings(monkeypatch, **{setting: None})
    assert _names(flags.promoFilterHelper(models)) == ["has", "missing"]


def _priced(name, current, promo, regular):
    return SimpleNamespace(
        name=name,
        lowest_promo_claim=None,
        lowest_promo_all=None,
        last_seen=None,
        final_current_price=current,
        final_promo_price=promo,
        final_regular_price=regular,
    )


def test_restricted_flag(monkeypatch):
    models = [
        Model({"username": "restricted", "id": 1, "isRestricted": True}),
        Model({"username": "not", "id": 2, "isRestricted": False}),
        # Fansly, and a placeholder for a deleted account, don't say
        Model({"username": "unknown", "id": 3}),
    ]
    _patch_settings(monkeypatch, restricted=True)
    assert _names(flags.promoFilterHelper(models)) == ["restricted"]
    _patch_settings(monkeypatch, restricted=False)
    assert _names(flags.promoFilterHelper(models)) == ["not", "unknown"]
    _patch_settings(monkeypatch)
    assert _names(flags.promoFilterHelper(models)) == ["restricted", "not", "unknown"]


@pytest.mark.parametrize(
    "option, default, expected",
    [
        (None, None, None), ("skip", None, False), ("only", None, True),
        (None, "skip", False), (None, "ONLY", True), (None, "nonsense", None),
        ("any", "skip", None), ("only", "skip", True),  # the option wins
    ],
)
def test_restricted_option_and_its_default(monkeypatch, option, default, expected):
    from ofscraper.utils.args.parse.commands.main import program

    argv = ["--restricted", option] if option else []
    params, _ = program.main(args=argv, standalone_mode=False, prog_name="OF-Scraper")
    assert params["restricted"] == option

    args = settings.get_args(copy=True)
    args.restricted = option
    monkeypatch.setattr(settings.read_args, "retriveArgs", lambda: args)
    if default:
        monkeypatch.setenv("RESTRICTED_USERS", default)
    assert settings.merged_settings().restricted is expected


def test_free_trial_flag(monkeypatch):
    models = [
        _priced("trial_current", 0, 5, 10),
        _priced("trial_promo", 5, 0, 10),
        _priced("paid", 5, 5, 10),
        _priced("free", 0, 0, 0),
    ]
    _patch_settings(monkeypatch, free_trial=True)
    assert _names(flags.promoFilterHelper(models)) == ["trial_current", "trial_promo"]
    _patch_settings(monkeypatch, free_trial=False)
    assert _names(flags.promoFilterHelper(models)) == ["paid", "free"]


def test_free_trial_flag_unknown_regular_price(monkeypatch):
    # final_regular_price is None when the API leaves the price out; it now
    # counts as 0, so neither account is a free trial
    unpriced_paid = _priced("unpriced_paid", 5, 5, None)
    unpriced_trial = _priced("unpriced_trial", 0, 5, None)

    # used to raise TypeError on unpriced_trial
    _patch_settings(monkeypatch, free_trial=True)
    assert flags.promoFilterHelper([unpriced_paid, unpriced_trial]) == []

    # used to keep only unpriced_paid
    _patch_settings(monkeypatch, free_trial=False)
    assert _names(flags.promoFilterHelper([unpriced_paid, unpriced_trial])) == [
        "unpriced_paid",
        "unpriced_trial",
    ]


@pytest.mark.parametrize(
    "setting, attr", [("renewal", "renewed"), ("sub_status", "active")]
)
def test_subtype_flags(monkeypatch, setting, attr):
    models = [
        SimpleNamespace(name="on", renewed="2024-01-01", active=True),
        SimpleNamespace(name="off", renewed=None, active=False),
    ]
    _patch_settings(monkeypatch, **{setting: True})
    assert _names(subtype.subType(models)) == ["on"]
    _patch_settings(monkeypatch, **{setting: False})
    assert _names(subtype.subType(models)) == ["off"]
    _patch_settings(monkeypatch, **{setting: None})
    assert _names(subtype.subType(models)) == ["on", "off"]


def test_sort_attrs_cover_every_sort_choice():
    option = sort_by_option(lambda: None).__click_params__[0]
    assert set(sort.SORT_ATTRS) == set(option.type.choices)
    for attr in sort.SORT_ATTRS.values():
        assert hasattr(Model, attr), attr


@pytest.mark.parametrize("key, attr", sorted(sort.SORT_ATTRS.items()))
def test_sort_by_each_key(monkeypatch, key, attr):
    def model(name, value):
        m = SimpleNamespace(name=name)
        if attr != "name":
            setattr(m, attr, value)
        return m

    # value order differs from name order, so a name sort can't pass by accident
    models = [model("a", 3), model("b", 1), model("c", 2)]
    expected = ["a", "b", "c"] if attr == "name" else ["b", "c", "a"]
    _patch_settings(monkeypatch, sort=key, desc=False)
    assert _names(sort.sort_models_helper(models)) == expected
    _patch_settings(monkeypatch, sort=key, desc=True)
    assert _names(sort.sort_models_helper(models)) == expected[::-1]


@pytest.mark.parametrize("desc", [False, True])
def test_sort_unknown_regular_price_as_zero(monkeypatch, desc):
    # final_regular_price is None when the API leaves the price out; it sorts
    # as 0 (it used to raise TypeError next to a number)
    models = [
        SimpleNamespace(name="paid", final_regular_price=5),
        SimpleNamespace(name="unknown", final_regular_price=None),
        SimpleNamespace(name="cheap", final_regular_price=1),
    ]
    expected = ["unknown", "cheap", "paid"]
    _patch_settings(monkeypatch, sort="regular-price", desc=desc)
    assert _names(sort.sort_models_helper(models)) == (
        expected[::-1] if desc else expected
    )


@pytest.mark.parametrize("key", [None, "unknown"])
def test_sort_falls_back_to_name(monkeypatch, key):
    models = [SimpleNamespace(name="b"), SimpleNamespace(name="a")]
    _patch_settings(monkeypatch, sort=key, desc=False)
    assert _names(sort.sort_models_helper(models)) == ["a", "b"]


@pytest.mark.parametrize("field", ["subscribed", "expired"])
@pytest.mark.parametrize("bound", ["before", "after"])
def test_date_bounds_exclude_only_unknown_dates(monkeypatch, field, bound):
    import arrow

    from ofscraper.filters.models.date import dateFilters

    known = Model({"id": 1, "subscribedByData": {
        "subscribeAt": "2023-01-01", "expiredAt": "2023-12-31"
    }})
    unknown = Model({"id": 2})
    _patch_settings(monkeypatch)
    assert dateFilters([known, unknown]) == [known, unknown]
    cutoff = arrow.get("2022" if bound == "after" else "2024")
    _patch_settings(monkeypatch, **{f"{field}_{bound}": cutoff})
    assert dateFilters([known, unknown]) == [known]


@pytest.mark.parametrize("bound, kept", [("before", 1), ("after", 2)])
def test_a_hidden_last_seen_counts_as_now(monkeypatch, bound, kept):
    import arrow

    from ofscraper.filters.models.date import dateFilters

    known = Model({"id": 1, "lastSeen": "2023-06-01T00:00:00+00:00"})
    unknown = Model({"id": 2})
    cutoff = arrow.get("2022" if bound == "after" else "2024")
    _patch_settings(monkeypatch, **{f"last_seen_{bound}": cutoff})
    assert dateFilters([known, unknown]) == [known, unknown][:kept]
