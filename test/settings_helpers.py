"""Validated settings stubs cloned from real merged_settings() defaults.

Replaces permissive ``__getattr__ -> None`` SimpleNamespace stubs in tests so
unspecified settings keep their real runtime types while misspelled or removed
setting names immediately raise KeyError / AttributeError.
"""

import copy

import click

import ofscraper.main.open.load  # noqa: F401  (import order: see conftest)
import ofscraper.utils.config.file as config_file
import ofscraper.utils.settings as app_settings
from ofscraper.utils.args.main import AutoDotDict
from ofscraper.utils.args.parse.commands.main import program

config_file.open_config()
_BASELINE_SETTINGS = copy.deepcopy(dict(app_settings.get_settings()))


def _collect_known_keys() -> frozenset[str]:
    import importlib

    keys = set(_BASELINE_SETTINGS.keys()) | {p.name for p in program.params if p.name}
    for sub in ("db", "live_tui", "manual", "message", "metadata", "paid", "post", "story"):
        mod = importlib.import_module(f"ofscraper.utils.args.parse.commands.{sub}")
        for obj in vars(mod).values():
            if isinstance(obj, click.Command):
                keys |= {p.name for p in obj.params if p.name}
    return frozenset(keys)


KNOWN_SETTINGS_KEYS = _collect_known_keys()


class StrictSettings(AutoDotDict):
    """AutoDotDict that rejects reads and writes of unknown setting names."""

    def __getattr__(self, attr: str):
        if attr.startswith("__") and attr.endswith("__"):
            raise AttributeError(attr)
        if attr not in KNOWN_SETTINGS_KEYS:
            raise AttributeError(f"Unknown setting or CLI option: {attr!r}")
        return self.get(attr)

    def __setattr__(self, attr: str, value):
        if (
            not (attr.startswith("__") and attr.endswith("__"))
            and attr not in KNOWN_SETTINGS_KEYS
        ):
            raise AttributeError(f"Unknown setting or CLI option: {attr!r}")
        self[attr] = value


def build_settings(**overrides) -> StrictSettings:
    unknown = sorted(set(overrides) - KNOWN_SETTINGS_KEYS)
    if unknown:
        raise KeyError(f"Unknown settings override(s): {', '.join(unknown)}")
    data = copy.deepcopy(_BASELINE_SETTINGS)
    data.update(overrides)
    return StrictSettings(data)
