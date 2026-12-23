"""Lines no log takes cost nothing: they stop at the logger, before they're put together."""

import copy
import logging
import queue
from types import SimpleNamespace

import pytest

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.utils.logs.logger as logger
import ofscraper.utils.logs.other as other
import ofscraper.utils.settings as settings

NAME = "test_log_unseen_lines"


@pytest.fixture
def queued(monkeypatch):
    lines = queue.Queue()
    monkeypatch.setattr(other, "global_log_queue", lines)
    # as if the log file were open already
    monkeypatch.setattr(other, "log_queue_listener", SimpleNamespace())
    yield lines
    logger.clearHandlers(NAME)


def _logger(monkeypatch, **levels):
    values = copy.copy(settings.get_settings())
    values.__dict__.update({"discord_level": "OFF", "output_level": "PROMPT", **levels})
    monkeypatch.setattr(settings, "get_settings", lambda: values)
    return logger.get_shared_logger(NAME)


@pytest.mark.parametrize(
    "log_level, output_level, lowest",
    [
        ("TRACE", "NORMAL", 5),
        ("DEBUG", "NORMAL", logging.DEBUG),
        ("NORMAL", "PROMPT", logging.INFO),
        ("OFF", "LOW", logging.WARNING),
        ("LOW", "DEBUG", logging.DEBUG),
    ],
)
def test_the_logger_takes_what_one_of_its_handlers_takes(monkeypatch, queued, log_level, output_level, lowest):
    log = _logger(monkeypatch, log_level=log_level, output_level=output_level)
    assert log.isEnabledFor(lowest)
    assert not log.isEnabledFor(lowest - 1)


def test_the_queue_gets_only_what_the_file_takes(monkeypatch, queued):
    log = _logger(monkeypatch, log_level="LOW", output_level="DEBUG")
    log.debug("only on the screen")
    log.warning("in the file")
    assert [queued.get_nowait().message for _ in range(queued.qsize())] == ["in the file"]
