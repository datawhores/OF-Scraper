"""The log file carries the name of the profile the run uses."""

import copy

import pytest

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.utils.dates as dates
import ofscraper.utils.paths.common as common
import ofscraper.utils.settings as settings


@pytest.mark.parametrize("own_file", [True, False])
@pytest.mark.parametrize("chosen, used", [("second", "second_profile"), (None, "main_profile")])
def test_the_log_file_is_named_after_the_profile_in_use(monkeypatch, tmp_path, own_file, chosen, used):
    values = copy.copy(settings.get_settings())
    values.profile = chosen
    monkeypatch.setattr(settings, "get_settings", lambda: values)
    monkeypatch.setattr(common.data, "get_main_profile", lambda *a, **k: "main_profile")
    monkeypatch.setattr(common.data, "get_rotate_logs", lambda *a, **k: own_file)
    monkeypatch.setattr(common, "get_log_folder", lambda: tmp_path)
    monkeypatch.setattr(dates, "dateDict", {"day": "2026-01-02", "now": "2026-01-02_03.04.05"})
    path = common.getlogpath().relative_to(tmp_path.resolve())
    if own_file:
        assert path.as_posix() == f"{used}_2026-01-02/ofscraper_{used}_2026-01-02_03.04.05.log"
    else:
        assert path.as_posix() == f"ofscraper_{used}_2026-01-02.log"
