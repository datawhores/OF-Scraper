"""A price bound of 0 counts as set everywhere a bound is checked, not only
in the filter itself (0 == False, so a falsy check drops it)."""

from types import SimpleNamespace

import pytest

import ofscraper.managers.model as model_manager
import ofscraper.prompts.utils.model_helpers as model_helpers

BOUNDS = [
    f"{price}_price_{end}"
    for price in ("promo", "regular", "current", "renewal")
    for end in ("min", "max")
]


class _Settings(SimpleNamespace):
    def __getattr__(self, name):
        return None


@pytest.mark.parametrize("bound", BOUNDS)
def test_a_zero_bound_is_an_active_filter(bound):
    # live mode only runs filter_models when this is True
    assert model_manager.ModelManager.has_active_filters(
        _Settings(**{bound: 0}), lists=False
    )


def test_no_filters_set():
    assert not model_manager.ModelManager.has_active_filters(_Settings(), lists=False)


@pytest.mark.parametrize("flag", model_manager.ModelManager.TRISTATE_FILTERS)
def test_an_off_flag_is_still_an_active_filter(flag):
    assert model_manager.ModelManager.has_active_filters(
        _Settings(**{flag: False}), lists=False
    )


def test_a_zero_bound_is_listed_in_the_filter_summary(monkeypatch, capsys):
    monkeypatch.setattr(
        model_manager.settings,
        "get_settings",
        lambda: _Settings(current_price_max=0),
    )
    model_manager.ModelManager()._print_filter_settings()
    assert "Current Price Max: 0" in capsys.readouterr().out


@pytest.mark.parametrize("price", ["promo", "regular", "renewal"])
@pytest.mark.parametrize("end", ["min", "max"])
def test_a_zero_bound_picks_the_price_column(monkeypatch, price, end):
    monkeypatch.setattr(
        model_helpers.settings,
        "get_settings",
        lambda: _Settings(**{f"{price}_price_{end}": 0}),
    )
    model = SimpleNamespace(
        final_current_price=7,
        final_promo_price=1,
        final_regular_price=2,
        final_renewal_price=3,
    )
    assert model_helpers.getPriceHelper(model).startswith(f"{price}_price:")
