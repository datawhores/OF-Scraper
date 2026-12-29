"""What someone without a saved login sees."""

import json
from types import SimpleNamespace

import pytest

import ofscraper.main.open.load  # noqa: F401  (imported first: see conftest)
import ofscraper.main.close.alerts as alerts
import ofscraper.main.close.exit_status as exit_status
import ofscraper.main.close.status_file as status_file
import ofscraper.prompts.prompt_groups.auth as auth_prompts
import ofscraper.utils.auth.make as make
import ofscraper.utils.auth.utils.warning.print as shown_login
import ofscraper.utils.checkers as checkers
import ofscraper.utils.interactive as interactive
from ofscraper.utils.auth.utils import browser_login

LOGIN = {
    "sess": "abc-this-is-the-secret-session-xyz",
    "auth_id": "77",
    "auth_uid": "",
    "user_agent": "Mozilla/5.0 (Test)",
    "x-bc": "123-this-is-the-secret-token-789",
}


@pytest.fixture
def printed(monkeypatch):
    lines = []
    console = SimpleNamespace(
        print=lambda *a, **k: lines.extend(map(str, a)), print_json=lines.append
    )
    monkeypatch.setattr(make.console_, "get_other_console", lambda: console)
    monkeypatch.setattr(make.console_, "get_console", lambda: console)
    return lines


def test_no_login_and_no_one_to_ask_isnt_a_rejected_login(monkeypatch, tmp_path, printed, caplog):
    sent, checked = [], []
    monkeypatch.setattr(make.common_paths, "get_auth_file", lambda *a: tmp_path / "auth.json")
    monkeypatch.setattr(interactive, "is_interactive", lambda: False)
    monkeypatch.setattr(alerts, "failing", lambda kind, message: sent.append(message))
    monkeypatch.setattr(status_file, "set_auth", lambda status: None)
    monkeypatch.setattr(checkers.init, "auth_status", lambda: checked.append(1) or ("DOWN", None))
    with caplog.at_level("INFO", logger="shared"), pytest.raises(SystemExit) as ended:
        checkers.check_auth()
    assert ended.value.code == exit_status.AUTH
    assert not checked
    assert "rejected" not in caplog.text + "".join(sent)
    assert "no complete OnlyFans login saved" in caplog.text and len(sent) == 1
    assert "".join(printed).count("You haven't logged in yet") == 1


def test_quit_with_an_incomplete_login_saved_ends_the_run(monkeypatch, tmp_path, printed):
    file = tmp_path / "auth.json"
    file.write_text(json.dumps({**LOGIN, "sess": ""}), encoding="utf-8")
    asked = []
    monkeypatch.setattr(make.common_paths, "get_auth_file", lambda *a: file)
    monkeypatch.setattr(make.prompts, "prompt_for_browser_auth", lambda **k: asked.append(1) or "quit")
    monkeypatch.setattr(checkers.init, "auth_status", lambda: pytest.fail("checked without a login"))
    with pytest.raises(SystemExit) as ended:
        checkers.check_auth()
    assert ended.value.code == 0 and asked == [1]


def test_the_easiest_way_to_log_in_comes_first(monkeypatch):
    shown = {}
    monkeypatch.setattr(browser_login, "installed", lambda: {"Edge": "edge"})
    monkeypatch.setattr(
        auth_prompts.promptClasses, "batchConverter", lambda q: shown.update(q) or {"browser": "quit"}
    )
    auth_prompts.prompt_for_browser_auth()
    assert shown["default"] == "Log In With Edge"
    assert [c for c in shown["choices"] if isinstance(c, str)][0] == "Log In With Edge"
    # without a browser to open, such as in Docker, the default is still a choice
    monkeypatch.setattr(browser_login, "installed", lambda: {})
    auth_prompts.prompt_for_browser_auth()
    assert shown["default"] in shown["choices"]


def test_the_login_isnt_shown_on_the_screen(printed):
    shown_login.print_auth_warning(LOGIN)
    text = "\n".join(printed)
    assert LOGIN["sess"] not in text and LOGIN["x-bc"] not in text
    # still enough to compare it with the browser's
    assert "abc...xyz (34 characters)" in text and LOGIN["user_agent"] in text


def test_the_check_says_what_each_value_is(printed):
    shown_login.print_auth_warning(LOGIN)
    text = "\n".join(printed)
    assert "{" not in text  # not the file's JSON
    assert "auth_uid" in text and "not set (only needed with 2FA)" in text
    printed.clear()
    shown_login.print_auth_warning({**LOGIN, "auth_uid": "88", "user_agent": "[/b] odd"})
    assert "not set" not in "".join(printed) and "88" in "".join(printed)


def test_a_login_from_a_browser_window_needs_no_check(monkeypatch, tmp_path, printed):
    """It was read from the browser, so there's nothing the user can have mistyped."""
    file = tmp_path / "auth.json"
    monkeypatch.setattr(make.common_paths, "get_auth_file", lambda: file)
    monkeypatch.setattr(make.auth_prompt, "browser_window_login", lambda name: dict(LOGIN))
    monkeypatch.setattr(make, "check_auth_warning", lambda auth: pytest.fail("asked"))
    assert make._make_auth_attempt(None, "Log In With Edge") == LOGIN
    assert json.loads(file.read_text(encoding="utf-8")) == LOGIN


def test_a_failed_login_is_the_last_thing_above_the_menu(monkeypatch, tmp_path, printed):
    above, choices = [], iter(["Log In With Edge", "quit"])

    def menu(**_):
        above.append(list(printed))
        printed.clear()
        return next(choices)

    def closed(name, path, site=None):
        raise browser_login.LoginError("The window was closed before you were logged in.")

    monkeypatch.setattr(make.common_paths, "get_auth_file", lambda *a: tmp_path / "auth.json")
    monkeypatch.setattr(make.settings, "get_settings", lambda: SimpleNamespace(auth_fail=False))
    monkeypatch.setattr(make.prompts, "prompt_for_browser_auth", menu)
    monkeypatch.setattr(browser_login, "installed", lambda: {"Edge": "edge"})
    monkeypatch.setattr(browser_login, "log_in", closed)
    assert make.make_auth() == (None, "quit")
    assert "Help with logging in" in above[0][-1]
    assert "You're not logged in yet" in above[1][-1]
    assert "The window was closed before you were logged in." in above[1][-1]


def test_a_rejected_login_is_explained_above_the_menu(monkeypatch, printed):
    monkeypatch.setattr(checkers.settings, "get_settings", lambda: SimpleNamespace(anon=False))
    monkeypatch.setattr(checkers.auth_file, "read_auth", lambda: LOGIN)
    monkeypatch.setattr(checkers.init, "auth_status", lambda: ("DOWN", None))
    monkeypatch.setattr(alerts, "failing", lambda *a: None)
    monkeypatch.setattr(status_file, "set_auth", lambda status: None)
    monkeypatch.setattr(checkers.make, "make_auth", lambda **k: (None, "quit"))
    with pytest.raises(SystemExit):
        checkers.check_auth()
    assert "OnlyFans didn't accept the saved login" in "".join(printed)
