"""OFSC_CAREFUL: one switch for the settings that slow the traffic down."""

from types import SimpleNamespace

import pytest

import ofscraper.commands.scraper.actions.utils.workers as workers
import ofscraper.utils.of_env as env_values
import ofscraper.utils.of_env.of_env as of_env

NORMAL = {
    "API_REQ_SEM_MAX": 12, "REASONABLE_MAX_PAGE": 50, "REASONABLE_MAX_PAGE_MESSAGES": 80,
    "SESSION_MIN_SLEEP": 0.5, "RATE_LIMIT_NUM_TRIES": 8,
}
CAREFUL = {
    "API_REQ_SEM_MAX": 2, "REASONABLE_MAX_PAGE": 1, "REASONABLE_MAX_PAGE_MESSAGES": 1,
    "SESSION_MIN_SLEEP": 3.0, "RATE_LIMIT_NUM_TRIES": 3,
}


@pytest.fixture
def environment(monkeypatch):
    for key in (*NORMAL, "CAREFUL", "MAXFILE_SEMAPHORE"):
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(f"OFSC_{key}", raising=False)

    def use(**variables):
        for name, value in variables.items():
            monkeypatch.setenv(name, value)
        of_env.getkeys(forced=True)

    yield use
    monkeypatch.undo()
    of_env.getkeys(forced=True)


def _values():
    return {key: of_env.getattr(key) for key in NORMAL}


@pytest.mark.parametrize("variables, expected", [
    ({}, NORMAL), ({"OFSC_CAREFUL": "false"}, NORMAL),
    ({"OFSC_CAREFUL": "true"}, CAREFUL), ({"OFSC_CAREFUL": "1"}, CAREFUL),
])
def test_it_changes_the_defaults_only_when_on(environment, variables, expected):
    environment(**variables)
    assert _values() == expected
    assert set(CAREFUL) == set(env_values.CAREFUL_DEFAULTS)


def test_a_value_you_set_is_kept(environment):
    environment(OFSC_CAREFUL="true", OFSC_API_REQ_SEM_MAX="5", SESSION_MIN_SLEEP="1")
    assert _values() == {**CAREFUL, "API_REQ_SEM_MAX": 5, "SESSION_MIN_SLEEP": 1.0}


@pytest.mark.parametrize("variables, configured, expected", [
    ({}, 6, 6), ({"OFSC_CAREFUL": "false"}, 6, 6), ({"OFSC_CAREFUL": "true"}, 6, 2), ({"OFSC_CAREFUL": "true"}, 1, 1),
    ({"OFSC_CAREFUL": "true", "MAXFILE_SEMAPHORE": "4"}, 6, 4),
])
def test_downloads_at_once(environment, monkeypatch, variables, configured, expected):
    environment(**variables)
    monkeypatch.setattr(workers.settings, "get_settings", lambda: SimpleNamespace(download_sems=configured))
    assert workers.get_max_workers() == expected
