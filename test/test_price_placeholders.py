"""The {current_price}, {regular_price}, {promo_price} and {renewal_price}
placeholders say Free or Paid as the price filters do."""

from types import SimpleNamespace

import pytest

import ofscraper.main.open.load  # noqa: F401 (import order, see conftest)
import ofscraper.classes.placeholder as placeholder


def _labels(monkeypatch, model):
    monkeypatch.setattr(
        placeholder.manager,
        "Manager",
        SimpleNamespace(current_model_manager=SimpleNamespace(get_model=lambda _u: model)),
    )
    holder = placeholder._ContentPlaceholder(None, "mp4")
    holder._variables = {}  # as the init wrappers start it
    holder.add_price_variables("creator_a")
    return {
        key: holder._variables[key]
        for key in ("current_price", "regular_price", "promo_price", "renewal_price")
    }


def _model(regular):
    return SimpleNamespace(
        final_current_price=0,
        final_regular_price=regular,
        final_promo_price=5,
        final_renewal_price=5,
    )


@pytest.mark.parametrize(
    "regular, label", [(None, "Free"), (0, "Free"), (5, "Paid")], ids=["unknown", "zero", "paid"]
)
def test_regular_price_label(monkeypatch, regular, label):
    # an unknown regular price counts as 0, as in --regular-price free (#918)
    labels = _labels(monkeypatch, _model(regular))
    assert labels == {
        "current_price": "Free",
        "regular_price": label,
        "promo_price": "Paid",
        "renewal_price": "Paid",
    }


def test_no_model_uses_the_placeholder_value(monkeypatch):
    value = placeholder.of_env.getattr("MODEL_PRICE_PLACEHOLDER")
    assert set(_labels(monkeypatch, None).values()) == {value}
