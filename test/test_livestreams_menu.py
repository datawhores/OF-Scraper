"""The main menu opens the livestream dashboard, as ``ofscraper live_tui`` does, and comes back after it."""

import logging
import sys

import pytest

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.prompts.promptConvert as prompt_classes
import ofscraper.prompts.prompt_groups.menu as menu_prompt
import ofscraper.sites as sites
import ofscraper.sites.fansly.live as live
import ofscraper.utils.args.accessors.output as output
import ofscraper.utils.checkers as checkers
import ofscraper.utils.menu as menu
import ofscraper.utils.settings as settings
from ofscraper.utils.args.parse.commands.main import program

LIVESTREAMS = "Livestreams: watch for and record"


@pytest.fixture
def opened(monkeypatch):
    """What each dashboard was opened with; the menu is answered with Livestreams twice, then Quit."""
    found = []
    args = settings.get_args(copy=True)
    args.update(program.main(args=[], standalone_mode=False, prog_name="OF-Scraper")[0])
    args.actions = {"download"}  # an earlier choice in this menu
    before = settings.get_args(copy=True)
    settings.update_args(args)
    answers = [LIVESTREAMS, LIVESTREAMS, "Quit"]
    monkeypatch.setattr(prompt_classes, "getChecklistSelection", lambda **kw: answers.pop(0))
    monkeypatch.setattr(menu_prompt, "_main_menu_status", lambda: "")
    monkeypatch.setattr(sites, "init_session_site", lambda: None)

    def login(**kw):
        found.append(("login", kw))
        # here, as pytest puts its own stdout in place after the fixtures
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)

    monkeypatch.setattr(checkers, "check_auth", login)

    def dashboard(watch, runner=None, menu=False, login_check=None):
        found.append((watch, menu, live.options()["tui"], live.options()["watch"], list(settings.get_args().actions)))
        return True

    monkeypatch.setattr("ofscraper.classes.live_tui.run_live_tui", dashboard)
    monkeypatch.setattr(output, "low_output", lambda: False)
    yield found
    settings.update_args(before)


def test_the_menu_opens_the_dashboard_and_comes_back(opened):
    assert menu.main_menu_action() is True
    assert opened == [("login", {"include_main_menu": True}), (True, True, True, True, [])] * 2


def test_the_next_menu_choice_gets_its_own_settings_back(opened):
    menu.main_menu_action()
    assert settings.get_args().actions == {"download"}
    assert not live.options()["tui"]
    assert not live.options()["watch"]


def test_the_settings_come_back_also_when_it_fails(opened, monkeypatch):
    def fails(**kw):
        opened.append("failed")
        raise RuntimeError("no")

    monkeypatch.setattr("ofscraper.classes.live_tui.run_live_tui", fails)
    assert menu.main_menu_action() is True
    assert "failed" in opened
    assert not live.options()["tui"]


def test_leaving_the_login_for_the_menu_isnt_an_error(opened, monkeypatch, caplog):
    def leaves(**kw):
        opened.append("left")
        raise checkers.AuthCheckLeft("back to the main menu")

    monkeypatch.setattr(checkers, "check_auth", leaves)
    with caplog.at_level(logging.INFO, logger="shared"):
        assert menu.main_menu_action() is True
    assert opened == ["left", "left"]
    assert not [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
