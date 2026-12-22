"""'Reset filters' in the model picker clears every advanced creator filter.

It used to leave the eight price bounds and the expired/subscribed dates in
place, so they kept applying and were still listed as active.
"""

from types import SimpleNamespace

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.utils.args.mutators.user as user_mutators
import ofscraper.utils.args.parse.arguments.advanced_user_filter as advanced


def _advanced_filter_names():
    names = []
    for attr in dir(advanced):
        if not attr.endswith("_option"):
            continue

        def target():
            pass

        getattr(advanced, attr)(target)
        names.extend(param.name for param in target.__click_params__)
    return names


def test_reset_clears_every_advanced_filter(monkeypatch):
    names = _advanced_filter_names()
    assert "current_price_max" in names and "subscribed_before" in names
    args = SimpleNamespace(**{name: 0 for name in names})
    monkeypatch.setattr(user_mutators.read_args, "retriveArgs", lambda: args)

    user_mutators.resetUserFilters()

    assert {name: getattr(args, name) for name in names} == dict.fromkeys(names)
    assert args.restricted == "any"  # None would bring OFSC_RESTRICTED_USERS back
