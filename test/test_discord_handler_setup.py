"""The Discord handler is only set up when it can send something (#859).

It used to make a session, a sending thread and an event loop for every
logger, with Discord off or no webhook too, and to install that loop as the
thread's current one, which the rest of the app then ran on. The loop now
comes from start-up (system.set_eventloop), and close() closes the session.
"""

import asyncio
import logging

import pytest

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.utils.config.data as config_data
import ofscraper.utils.logs.other as other
import ofscraper.utils.settings as settings
import ofscraper.utils.system.system as system
from ofscraper.utils.logs.classes.handlers.discord import DiscordHandler

WEBHOOK = "https://discord.com/api/webhooks/1/token"


def _discord_handlers(log):
    return [h for h in log.handlers if isinstance(h, DiscordHandler)]


@pytest.fixture
def log():
    log = logging.getLogger("test_discord_handler_setup")
    yield log
    for handler in log.handlers:
        handler.close()
    log.handlers.clear()


class _Settings:
    """The real settings, with a few values replaced."""

    def __init__(self, real, **values):
        self._real = real
        self.__dict__.update(values)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _setup(monkeypatch, log, level, webhook):
    stub = _Settings(settings.get_settings(), discord_level=level, log_level="OFF")
    monkeypatch.setattr(settings, "get_settings", lambda: stub)
    monkeypatch.setattr(config_data, "get_discord", lambda *a, **k: webhook)
    other.add_other_handler(log)
    return _discord_handlers(log)


@pytest.mark.parametrize(
    "level,webhook", [("OFF", WEBHOOK), ("NORMAL", ""), ("SUMMARY", None)]
)
def test_no_handler_when_nothing_can_be_sent(monkeypatch, log, level, webhook):
    assert _setup(monkeypatch, log, level, webhook) == []


@pytest.mark.parametrize("level", ["LOW", "NORMAL", "SUMMARY"])
def test_a_handler_with_a_webhook_and_a_level(monkeypatch, log, level):
    assert len(_setup(monkeypatch, log, level, WEBHOOK)) == 1


def test_the_handler_leaves_the_event_loop_alone(monkeypatch):
    monkeypatch.setattr(config_data, "get_discord", lambda *a, **k: WEBHOOK)
    handler = DiscordHandler()
    try:
        # conftest detached the loop; making a handler doesn't install one
        with pytest.raises(RuntimeError):
            asyncio.get_event_loop()
        assert not hasattr(handler, "loop")
    finally:
        handler.close()


def test_close_closes_the_session(monkeypatch):
    monkeypatch.setattr(config_data, "get_discord", lambda *a, **k: WEBHOOK)
    handler = DiscordHandler()
    session = handler.sess._session
    handler.close()
    assert session.is_closed
    assert not handler._thread.is_alive()


def test_start_up_installs_the_event_loop(monkeypatch):
    # no uvloop policy here: the policy is process-wide
    monkeypatch.setattr(system.platform, "system", lambda: "Windows")
    system.set_eventloop()
    loop = asyncio.get_event_loop()
    assert not loop.is_closed()
