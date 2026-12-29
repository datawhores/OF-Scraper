"""size_min / size_max: 0 set in the cart sidebar means no limit.

The sidebar writes 0 for an empty box. Merging used ``args.size_max or
config``, so a 0 fell back to the config's limit and the box looked ignored.
Only an unset value (None, the CLI default) should fall back.
"""

import pytest
from hypothesis import given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st

import ofscraper.utils.args.accessors.read as read_args
import ofscraper.utils.config.data as config_data
import ofscraper.utils.settings as settings

CONFIG_MAX = 500 * 1024**2
CONFIG_MIN = 1024**2


@pytest.fixture
def merge(monkeypatch):
    monkeypatch.setattr(config_data, "get_filesize_max", lambda *a, **k: CONFIG_MAX)
    monkeypatch.setattr(config_data, "get_filesize_min", lambda *a, **k: CONFIG_MIN)

    def run(size_min, size_max):
        args = settings.get_args(copy=True)
        args.size_min = size_min
        args.size_max = size_max
        monkeypatch.setattr(read_args, "retriveArgs", lambda: args)
        merged = settings.merged_settings()
        return merged.size_min, merged.size_max

    return run


def test_zero_overrides_the_config_limit(merge):
    assert merge(0, 0) == (0, 0)


def test_a_value_overrides_the_config_limit(merge):
    assert merge(2048, 4096) == (2048, 4096)


def test_unset_falls_back_to_the_config(merge):
    assert merge(None, None) == (CONFIG_MIN, CONFIG_MAX)


@pytest.mark.parametrize("value, expected", [
    ("..2kb", (CONFIG_MIN, 2000)),  # the left-out end comes from the config
    ("2kb..", (2000, CONFIG_MAX)),
    ("0..0", (0, 0)),  # 0 is no limit, as with --size-min 0
    ("2kb..0", (2000, 0)),  # a minimum, and no maximum even if the config sets one
])
def test_size_range_falls_back_to_the_config_for_a_missing_end(merge, value, expected):
    from ofscraper.utils.args.parse.commands.main import program

    params, _ = program.main(args=["--size", value], standalone_mode=False)
    assert merge(params["size_min"], params["size_max"]) == expected


@pytest.mark.parametrize("value, expected", [("30..0", (30, 0)), ("0..30", (0, 30))])
def test_length_range_takes_0_as_no_maximum(value, expected):
    from ofscraper.utils.args.parse.commands.main import program

    params, _ = program.main(args=["--length", value], standalone_mode=False)
    assert (params["length_min"], params["length_max"]) == expected


def test_a_range_the_wrong_way_round_is_still_refused():
    import click

    from ofscraper.utils.args.parse.commands.main import program

    with pytest.raises(click.BadParameter, match="2kb is bigger than 1kb"):
        program.main(args=["--size", "2kb..1kb"], standalone_mode=False)


@pytest.mark.parametrize("value, seconds", [
    ("90", 90),
    ("30s", 30),
    ("10m", 600),
    ("1h30m", 5400),
    ("1h 2m 3s", 3723),
    ("2 minutes", 120),
    ("1.5m", 90),
    # exact whole-second decimals that IEEE-754 float misses (4.1 * 60 == 245.99999999999997)
    ("4.1m", 246),
    ("4.2m", 252),
])
def test_length_takes_seconds_or_a_duration(value, seconds):
    from ofscraper.utils.args.parse.commands.main import program

    params, _ = program.main(args=["--length-max", value], standalone_mode=False)
    assert params["length_max"] == seconds


@pytest.mark.parametrize("value, expected", [("30s..10m", (30, 600)), ("30s..0s", (30, 0))])
def test_length_range_takes_durations(value, expected):
    from ofscraper.utils.args.parse.commands.main import program

    params, _ = program.main(args=["--length", value], standalone_mode=False)
    assert (params["length_min"], params["length_max"]) == expected


@pytest.mark.parametrize("value", ["-5", "ten", "5x", "1.2s", "0.11m", "", "²"])
def test_length_refuses_what_isnt_a_duration(value):
    import click

    from ofscraper.utils.args.parse.commands.main import program

    with pytest.raises(click.BadParameter):
        program.main(args=["--length-min", value], standalone_mode=False)


@pytest.mark.parametrize("value", [True, False])
def test_duration_type_refuses_booleans(value):
    import click

    from ofscraper.utils.args.types.duration import DurationType

    with pytest.raises(click.BadParameter):
        DurationType().convert(value, None, None)


@given(hours=st.integers(0, 99), minutes=st.integers(0, 59), seconds=st.integers(0, 59))
@hypothesis_settings(max_examples=40, deadline=None)
def test_a_duration_is_its_seconds(hours, minutes, seconds):
    from ofscraper.utils.args.types.duration import DurationType

    text = f"{hours}h{minutes}m{seconds}s"
    assert DurationType().convert(text, None, None) == hours * 3600 + minutes * 60 + seconds
    assert DurationType().convert(str(hours * 3600 + minutes * 60 + seconds), None, None) == DurationType().convert(
        text, None, None
    )
