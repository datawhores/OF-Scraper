"""Warnings of Python and the libraries, and errors in background threads, are
in the log file."""

import copy
import logging
import threading
import warnings

import pytest

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.utils.config.data as config_data
import ofscraper.utils.logs.close as close
import ofscraper.utils.logs.logger as logger
import ofscraper.utils.logs.other as other
import ofscraper.utils.settings as settings


@pytest.fixture
def start(monkeypatch, tmp_path):
    """start(log_level) sets up the log; it gives back a function that closes it and reads the file."""
    shared, root = logging.getLogger("shared"), logging.getLogger()
    before = shared.level, shared.propagate, shared.handlers[:], root.handlers[:]
    shared.handlers.clear()
    path = tmp_path / "x.log"
    monkeypatch.setattr(other.common_paths, "getlogpath", lambda: path)
    monkeypatch.setattr(other, "log_queue_listener", None)
    monkeypatch.setattr(config_data, "get_discord", lambda *a, **k: "")

    def start(level="DEBUG"):
        values = copy.copy(settings.get_settings())
        values.discord_level, values.log_level, values.output_level = "OFF", level, "PROMPT"
        monkeypatch.setattr(settings, "get_settings", lambda: values)
        logger.get_shared_logger()

        def read():
            close.gracefulClose()
            return path.read_text(encoding="utf-8")

        return read

    yield start
    close.gracefulClose()
    shared.setLevel(before[0])
    shared.propagate, shared.handlers[:] = before[1], before[2]
    assert root.handlers == before[3]


def test_a_librarys_warnings_are_in_the_file(start, capsys):
    read = start()
    library = logging.getLogger("some_library.connection")
    library.warning("retrying")
    library.info("a request")
    text = read()
    assert text.count("retrying") == 1
    assert "a request" not in text
    assert "retrying" not in capsys.readouterr().err


def test_a_librarys_warning_is_masked_like_other_lines(start):
    read = start()
    logging.getLogger("some_library").warning("failed: https://cdn.example.invalid/x?Policy=abc123&x=1")
    text = read()
    assert "abc123" not in text and "Policy={hidden}" in text


@pytest.mark.filterwarnings("always")
def test_a_python_warning_is_in_the_file(start):
    read = start()
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        logging.captureWarnings(False)
        logging.captureWarnings(True)
        warnings.warn("this will change", RuntimeWarning, stacklevel=1)
    assert "RuntimeWarning: this will change" in read()


def _run(target):
    thread = threading.Thread(target=target, name="worker-7")
    thread.start()
    thread.join()


def test_an_error_that_ends_a_thread_is_in_the_file(start, capsys):
    def fails():
        raise ValueError("no answer")

    read = start()
    _run(fails)
    text = read()
    assert "A background thread stopped (worker-7): ValueError: no answer" in text
    assert "in fails" in text  # where it happened
    assert "Traceback" not in capsys.readouterr().err


def test_a_thread_that_exits_on_purpose_isnt_an_error(start):
    def leaves():
        raise SystemExit

    read = start()
    _run(leaves)
    assert "background thread" not in read()


def test_a_second_setup_doesnt_double_the_lines(start):
    read = start()
    logger.resetLogger()
    logging.getLogger("some_library").warning("retrying")
    assert read().count("retrying") == 1


def test_everything_is_as_before_once_the_log_is_closed(start):
    shown, hook = warnings.showwarning, threading.excepthook
    start()()
    assert threading.excepthook is hook
    assert warnings.showwarning is shown


def test_without_a_log_file_the_warnings_stay_where_they_were(start):
    root = logging.getLogger().handlers[:]
    start("OFF")
    assert logging.getLogger().handlers == root


def test_without_a_log_file_python_shows_them_itself(start, monkeypatch):
    def hook(args):
        pass

    monkeypatch.setattr(threading, "excepthook", hook)
    root = logging.getLogger().handlers[:]
    start("OFF")
    assert threading.excepthook is hook
    assert logging.getLogger().handlers == root
    close.gracefulClose()
    assert threading.excepthook is hook


def test_a_file_for_errors_only_leaves_the_warnings_to_python(start, monkeypatch):
    before, root = threading.excepthook, logging.getLogger().handlers[:]
    start("PROMPT")
    assert logging.getLogger().handlers == root
    assert threading.excepthook is not before
    close.gracefulClose()
    assert threading.excepthook is before


def test_the_db_loggers_lines_are_in_the_file_once(start):
    db = logging.getLogger("db")
    before = db.level, db.propagate, db.handlers[:]
    read = start()
    try:
        other.add_other_handler(db)
        db.warning("a table")
        assert read().count("a table") == 1
    finally:
        db.setLevel(before[0])
        db.propagate, db.handlers[:] = before[1], before[2]
