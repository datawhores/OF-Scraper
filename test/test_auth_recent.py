"""A login that has just worked isn't checked again for 30 minutes (``utils/auth/recent.py``)."""

import json

import pytest

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.data.api.init as init
import ofscraper.sites as sites
import ofscraper.sites.fansly.auth as fansly_auth
import ofscraper.utils.auth.recent as recent
import ofscraper.utils.checkers as checkers
import ofscraper.utils.events as events
import ofscraper.utils.interactive as interactive
import ofscraper.utils.menu as menu
import ofscraper.utils.paths.common as common_paths
import ofscraper.utils.profiles.data as profile_data


@pytest.fixture
def login(tmp_path, monkeypatch):
    """The saved login's file, the clock, and the site and profile in use."""
    state = {"now": 1000.0, "site": "onlyfans", "profile": "main_profile", "file": tmp_path / "auth.json"}
    state["file"].write_text(json.dumps({"auth": {"sess": "one"}}), encoding="utf-8")
    monkeypatch.setattr(common_paths, "get_auth_file", lambda: state["file"])
    monkeypatch.setattr(recent, "_now", lambda: state["now"])
    monkeypatch.setattr(recent, "_worked", None)
    monkeypatch.setattr(sites, "is_fansly", lambda: False)
    monkeypatch.setattr(sites, "current_site", lambda: state["site"])
    monkeypatch.setattr(profile_data, "get_active_profile", lambda: state["profile"])
    return state


def test_it_lasts_30_minutes(login):
    assert not recent.worked_recently()
    recent.worked()
    login["now"] += 30 * 60 - 1
    assert recent.worked_recently()
    login["now"] += 1
    assert not recent.worked_recently()


def test_a_clock_set_back_doesnt_make_it_last(login):
    recent.worked()
    login["now"] -= 1
    assert not recent.worked_recently()


@pytest.mark.parametrize("changed", ["site", "profile"])
def test_another_site_or_profile_is_checked(login, changed):
    recent.worked()
    login[changed] = "another"
    assert not recent.worked_recently()


def test_a_changed_or_missing_login_is_checked(login):
    recent.worked()
    login["file"].write_text(json.dumps({"auth": {"sess": "two"}}), encoding="utf-8")
    assert not recent.worked_recently()
    login["file"].unlink()
    assert not recent.worked_recently()
    recent.worked()  # nothing to remember it by
    assert not recent.worked_recently()


def test_a_missing_or_empty_fansly_login_is_checked(login, monkeypatch):
    monkeypatch.setattr(sites, "is_fansly", lambda: True)
    auth = fansly_auth.empty()
    monkeypatch.setattr(fansly_auth, "read_auth", lambda: auth)
    recent.worked()
    assert not recent.worked_recently()
    auth["authorization_token"] = "   "
    recent.worked()
    assert not recent.worked_recently()
    auth["authorization_token"] = "token"
    recent.worked()
    assert recent.worked_recently()


def test_an_onlyfans_file_with_no_login_in_it_is_checked(login):
    import ofscraper.utils.auth.utils.dict as auth_dict

    for payload in ({"auth": None}, auth_dict.get_empty(), {"auth": auth_dict.get_empty()}, 123, {"auth": 123}):
        login["file"].write_text(json.dumps(payload), encoding="utf-8")
        recent.worked()
        assert not recent.worked_recently(), f"should reject {payload!r}"


def test_the_login_check_remembers_and_forgets(login, monkeypatch):
    status = "UP"
    monkeypatch.setattr(checkers, "_need_login", lambda: None)
    monkeypatch.setattr(init, "auth_status", lambda: (status, None))
    checkers.check_auth()
    assert recent.worked_recently()
    status = "DOWN"
    with interactive.tui_owns_terminal(), pytest.raises(SystemExit):
        checkers.check_auth()
    assert not recent.worked_recently()


def test_a_creator_a_run_finished_counts(login):
    with menu._finished_creators_show_the_login_works():
        events.emit_sync("creator_finished", username="a_creator", status="failed")
        assert not recent.worked_recently()
        events.emit_sync("creator_finished", username="a_creator", status="done")
        assert recent.worked_recently()
    recent.rejected()
    events.emit_sync("creator_finished", username="a_creator", status="done")
    assert not recent.worked_recently()


def test_a_login_that_cant_be_written_as_json_is_checked(login, monkeypatch):
    import ofscraper.utils.auth.utils.dict as auth_dict

    monkeypatch.setattr(auth_dict, "get_auth_dict", lambda: {"sess": b"one"})
    recent.worked()
    assert not recent.worked_recently()
