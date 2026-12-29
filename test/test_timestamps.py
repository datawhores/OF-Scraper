import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from ofscraper.utils.timestamps import parse_utc

UTC = timezone.utc


@pytest.mark.parametrize("value", [None, "", "   ", 5, "not a date", "2026-13-01"])
def test_missing_or_invalid_values_are_none(value):
    assert parse_utc(value) is None


@pytest.mark.parametrize(
    "value",
    [
        "2026-12-15T05:00:00Z",
        "2026-12-15T05:00:00z",
        "2026-12-15T05:00:00+00:00",
        "2026-12-15T05:00:00",
        " 2026-12-15T00:00:00-05:00 ",
    ],
)
def test_values_are_returned_in_utc(value):
    parsed = parse_utc(value)
    assert parsed == datetime(2026, 12, 15, 5, tzinfo=UTC)
    assert parsed.utcoffset() == timedelta(0)


def test_health_and_multi_profile_share_the_parser():
    import ofscraper.commands.health as health
    import ofscraper.commands.scraper.multi_profile as multi_profile

    assert health.parse_utc is multi_profile.parse_utc is parse_utc


@pytest.mark.slow
def test_health_imports_without_settings():
    code = (
        "import sys, ofscraper.commands.health;"
        "sys.exit('ofscraper.utils.settings' in sys.modules)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-2000:]


def test_a_date_that_leaves_the_calendar_in_utc_is_invalid():
    from ofscraper.utils.timestamps import parse_utc

    # year 1 at +05:00 would be in year 0 in UTC
    assert parse_utc("0001-01-01T00:00:00+05:00") is None
