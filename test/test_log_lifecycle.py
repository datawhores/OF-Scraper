"""The log over a long run: a new file per daemon pass, one Discord sender, and
an end that neither hangs nor loses lines."""

import copy
import logging
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.utils.config.data as config_data
import ofscraper.utils.dates as dates
import ofscraper.utils.logs.classes.handlers.discord as discord
import ofscraper.utils.logs.close as close
import ofscraper.utils.logs.logger as logger
import ofscraper.utils.logs.other as other
import ofscraper.utils.settings as settings
from ofscraper.utils.logs.classes.handlers.text import TextHandler

WEBHOOK = "https://discord.com/api/webhooks/1/token"


@pytest.fixture
def run(monkeypatch, tmp_path):
    """A run with its own log folder; `values` are its settings."""
    values = copy.copy(settings.get_settings())
    values.discord_level, values.log_level, values.output_level = "OFF", "DEBUG", "PROMPT"
    names = iter(["first.log", "second.log", "third.log"])
    run = SimpleNamespace(settings=values, folder=tmp_path, new_name=True, path=None)

    def path():
        if run.path is None or run.new_name:
            run.path = tmp_path / next(names)
        return run.path

    monkeypatch.setattr(settings, "get_settings", lambda: values)
    monkeypatch.setattr(other.common_paths, "getlogpath", path)
    monkeypatch.setattr(config_data, "get_discord", lambda *a, **k: WEBHOOK)
    monkeypatch.setattr(dates, "dateDict", None)
    monkeypatch.setattr(other, "log_queue_listener", None)
    loggers = [logging.getLogger(name) for name in ("shared", "ofscraper_download", "db")]
    before = [(log, log.level, log.propagate, log.handlers[:]) for log in loggers]
    for log in loggers:
        log.handlers.clear()
    yield run
    close.gracefulClose()
    for log, level, log.propagate, log.handlers[:] in before:
        log.setLevel(level)


def _read(run, name):
    return (run.folder / name).read_text(encoding="utf-8")


def test_each_daemon_pass_has_its_own_log_file(run):
    log = logger.get_shared_logger()
    log.info("before")
    logger.resetLogger()
    log.info("after")
    close.gracefulClose()
    assert "before" in _read(run, "first.log") and "after" not in _read(run, "first.log")
    assert "after" in _read(run, "second.log") and "before" not in _read(run, "second.log")


def test_one_file_a_day_goes_on_in_the_same_file(run):
    run.new_name = False
    log = logger.get_shared_logger()
    listener = other.log_queue_listener
    log.info("before")
    logger.resetLogger()
    log.info("after")
    assert other.log_queue_listener is listener
    close.gracefulClose()
    assert _read(run, "first.log").count("before") == _read(run, "first.log").count("after") == 1


def test_a_new_file_that_cant_be_opened_keeps_the_last_one(run, monkeypatch):
    log = logger.get_shared_logger()

    def full(formatter):
        raise OSError("No space left on device")

    monkeypatch.setattr(other, "_open_log_file", full)
    logger.resetLogger()
    log.info("after")
    close.gracefulClose()
    assert "using the last one" in _read(run, "first.log") and "after" in _read(run, "first.log")


def test_a_screen_goes_on_showing_the_log_in_the_next_pass(run):
    logger.get_shared_logger()
    widget = object()
    logger.add_widget(widget)
    logger.resetLogger()
    shown = [h.widget for h in logging.getLogger("shared").handlers if isinstance(h, TextHandler)]
    assert shown == [widget]
    logger.remove_widget(widget)


def test_all_loggers_send_through_one_discord_handler(run, monkeypatch):
    made = []
    init = discord.DiscordHandler.__init__
    monkeypatch.setattr(discord.DiscordHandler, "__init__", lambda self: (made.append(self), init(self))[1])
    run.settings.discord_level = "NORMAL"
    logger.get_shared_logger()
    logger.get_shared_logger("ofscraper_download")
    for _ in range(3):
        other.add_other_handler(logging.getLogger("db"))
    logger.resetLogger()
    assert len(made) == 1 and made[0].sends_to(WEBHOOK)
    monkeypatch.setattr(close, "sendCloseMessage", lambda: None)
    close.gracefulClose()
    assert not made[0]._thread.is_alive()
    assert logging.getLogger("db").handlers == []


def _handler(monkeypatch, send):
    monkeypatch.setattr(config_data, "get_discord", lambda *a, **k: WEBHOOK)
    handler = discord.DiscordHandler()
    monkeypatch.setattr(handler.sess, "requests", send)
    return handler


def test_closing_doesnt_wait_forever_for_discord(monkeypatch):
    monkeypatch.setattr(discord, "CLOSE_WAIT", 0.3)
    handler = _handler(monkeypatch, lambda *a, **k: time.sleep(3))
    handler.send_message("a line")
    start = time.monotonic()
    handler.close()
    assert time.monotonic() - start < 2


def test_closing_waits_while_lines_are_still_being_sent(monkeypatch):
    monkeypatch.setattr(discord, "CLOSE_WAIT", 0.5)
    sent = []

    def send(*args, json, **kwargs):
        time.sleep(0.2)
        sent.append(json["content"])
        raise ConnectionError

    handler = _handler(monkeypatch, send)
    for number in range(5):
        handler.send_message(f"line {number}")
    handler.close()
    assert len(sent) == 5


def test_a_failed_send_is_logged_once_and_not_printed(monkeypatch, caplog, capsys):
    def send(*args, **kwargs):
        raise ConnectionError(WEBHOOK)

    handler = _handler(monkeypatch, send)
    capsys.readouterr()
    with caplog.at_level(logging.WARNING, logger="shared"):
        for _ in range(3):
            handler.send_message("a line")
        handler.close()
    assert [r.message for r in caplog.records] == ["Couldn't send log lines to Discord: ConnectionError"]
    assert caplog.records[0].skip_discord
    assert capsys.readouterr().out == ""


@pytest.mark.slow
def test_a_run_that_ends_early_keeps_its_last_lines(tmp_path):
    script = f"""
import logging, types, pathlib
import ofscraper.main.open.load
import ofscraper.utils.logs.other as other, ofscraper.utils.settings as settings
other.common_paths.getlogpath = lambda: pathlib.Path({str(tmp_path / "x.log")!r})
settings.get_settings = lambda: types.SimpleNamespace(discord_level="OFF", log_level="DEBUG")
log = logging.getLogger("early"); log.propagate = False
other.add_other_handler(log)
for number in range(500):
    log.info(f"line {{number}}")
raise SystemExit(1)
"""
    subprocess.run([sys.executable, "-c", script], timeout=60, capture_output=True)
    assert "line 499" in (tmp_path / "x.log").read_text(encoding="utf-8")


def _discord_loggers():
    return [name for name in other.DISCORD_LOGGERS if other.discord_handler in logging.getLogger(name).handlers]


def test_another_webhook_replaces_the_sender_in_every_logger(run, monkeypatch):
    run.settings.discord_level = "NORMAL"
    logger.get_shared_logger()
    logger.get_shared_logger("ofscraper_download")
    first = other.discord_handler
    monkeypatch.setattr(config_data, "get_discord", lambda *a, **k: WEBHOOK + "2")
    logger.resetLogger()
    assert other.discord_handler is not first and not first._thread.is_alive()
    assert _discord_loggers() == ["shared", "ofscraper_download"]
    assert first not in logging.getLogger("ofscraper_download").handlers
    other.stop_discord()


def test_the_end_of_the_log_file_tells_of_lines_discord_didnt_get(run, monkeypatch):
    run.settings.discord_level = "NORMAL"
    log = logger.get_shared_logger()

    def send(*args, **kwargs):
        time.sleep(0.2)
        raise ConnectionError

    monkeypatch.setattr(other.discord_handler.sess, "requests", send)
    log.info("the last line")
    close.gracefulClose()
    assert "Couldn't send log lines to Discord" in _read(run, "first.log")
    assert other.discord_handler is None


def test_a_message_being_sent_keeps_its_connection(monkeypatch):
    monkeypatch.setattr(discord, "CLOSE_WAIT", 0.05)
    open_after = []
    handler = _handler(monkeypatch, lambda *a, **k: (time.sleep(0.2), open_after.append(not handler.sess._session.is_closed)))
    handler.send_message("a line")
    handler.close()
    handler._thread.join(5)
    assert open_after == [True]
    assert handler.sess._session.is_closed


@pytest.mark.parametrize("off", ["level", "webhook"])
def test_turning_discord_off_while_running_stops_the_sender(run, monkeypatch, off):
    run.settings.discord_level = "NORMAL"
    logger.get_shared_logger()
    logger.get_shared_logger("ofscraper_download")
    sender = other.discord_handler
    if off == "level":
        run.settings.discord_level = "OFF"
    else:
        monkeypatch.setattr(config_data, "get_discord", lambda *a, **k: "")
    logger.resetLogger()
    assert other.discord_handler is None and not sender._thread.is_alive()
    assert sender not in logging.getLogger("ofscraper_download").handlers


def test_add_other_and_stdout_handler_close_replaced_non_shared_handlers(run):
    import ofscraper.utils.logs.stdout as stdout_logs

    closed = []

    class TrackingHandler(logging.Handler):
        def emit(self, record):
            pass

        def close(self):
            closed.append(self)
            super().close()

    run.settings.discord_level = "NORMAL"
    logger.get_shared_logger()
    shared_discord = other.discord_handler
    assert shared_discord is not None

    db_log = logging.getLogger("db")
    h_other = TrackingHandler()
    db_log.addHandler(h_other)
    db_log.addHandler(shared_discord)
    other.add_other_handler(db_log, clear=True)
    assert h_other in closed
    # The shared discord handler singleton must remain alive
    assert other.discord_handler is shared_discord
    assert shared_discord._thread.is_alive()

    h_stdout = TrackingHandler()
    db_log.addHandler(h_stdout)
    stdout_logs.add_stdout_handler(db_log, clear=True)
    assert h_stdout in closed


def test_text_handler_schedules_worker_writes_without_blocking_ui_thread():
    import threading

    scheduled = []
    written = []
    widget = SimpleNamespace(
        is_attached=True,
        write=written.append,
        app=SimpleNamespace(
            is_running=True,
            _thread_id=threading.get_ident(),
            call_later=lambda fn, *args: scheduled.append((fn, args)),
        ),
    )
    handler = TextHandler()
    handler.widget = widget

    # Emit from a worker thread via handle() (which holds handler.lock) while
    # the UI thread is NOT pumping callbacks yet: emit() must return without
    # waiting for the UI thread, avoiding lock inversion / shutdown deadlocks.
    def worker():
        handler.handle(
            logging.LogRecord("shared", logging.INFO, __file__, 1, "from worker", None, None)
        )

    t = threading.Thread(target=worker)
    t.start()
    t.join(timeout=2)
    assert not t.is_alive()
    assert written == []
    assert len(scheduled) == 1

    # UI thread itself can still log directly without deadlocking
    handler.handle(
        logging.LogRecord("shared", logging.INFO, __file__, 1, "from ui", None, None)
    )
    assert written == ["from ui"]

    # When the UI thread later pumps the queued callback, it writes the message
    fn, args = scheduled.pop()
    fn(*args)
    assert written == ["from ui", "from worker"]

    # If the widget detaches before a queued callback runs, it is a safe no-op
    t2 = threading.Thread(target=worker)
    t2.start()
    t2.join(timeout=2)
    assert not t2.is_alive()
    widget.is_attached = False
    fn2, args2 = scheduled.pop()
    fn2(*args2)
    assert written == ["from ui", "from worker"]


def test_text_handler_ignores_closed_loop_runtime_error():
    import threading

    errors = []

    def closed_loop(*_args):
        raise RuntimeError("Event loop is closed")

    widget = SimpleNamespace(
        is_attached=True,
        write=lambda _msg: None,
        app=SimpleNamespace(
            is_running=True,
            _thread_id=threading.get_ident(),
            call_later=closed_loop,
        ),
    )
    handler = TextHandler()
    handler.widget = widget
    handler.handleError = errors.append

    t = threading.Thread(
        target=lambda: handler.handle(
            logging.LogRecord("shared", logging.INFO, __file__, 1, "late", None, None)
        )
    )
    t.start()
    t.join(timeout=2)
    assert not t.is_alive()
    assert errors == []


# ----------------------------------------------------------------------
# From test_log_file_profile.py and test_log_unseen_lines.py
# ----------------------------------------------------------------------

import queue

import ofscraper.utils.paths.common as common_paths


@pytest.mark.parametrize("own_file", [True, False])
@pytest.mark.parametrize("chosen, used", [("second", "second_profile"), (None, "main_profile")])
def test_the_log_file_is_named_after_the_profile_in_use(monkeypatch, tmp_path, own_file, chosen, used):
    values = copy.copy(settings.get_settings())
    values.profile = chosen
    monkeypatch.setattr(settings, "get_settings", lambda: values)
    monkeypatch.setattr(common_paths.data, "get_main_profile", lambda *a, **k: "main_profile")
    monkeypatch.setattr(common_paths.data, "get_rotate_logs", lambda *a, **k: own_file)
    monkeypatch.setattr(common_paths, "get_log_folder", lambda: tmp_path)
    monkeypatch.setattr(dates, "dateDict", {"day": "2026-01-02", "now": "2026-01-02_03.04.05"})
    path = common_paths.getlogpath().relative_to(tmp_path.resolve())
    if own_file:
        assert path.as_posix() == f"{used}_2026-01-02/ofscraper_{used}_2026-01-02_03.04.05.log"
    else:
        assert path.as_posix() == f"ofscraper_{used}_2026-01-02.log"


_UNSEEN_LOGGER_NAME = "test_log_unseen_lines"


@pytest.fixture
def queued(monkeypatch):
    lines = queue.Queue()
    monkeypatch.setattr(other, "global_log_queue", lines)
    monkeypatch.setattr(other, "log_queue_listener", SimpleNamespace())
    yield lines
    logger.clearHandlers(_UNSEEN_LOGGER_NAME)


def _unseen_logger(monkeypatch, **levels):
    values = copy.copy(settings.get_settings())
    values.__dict__.update({"discord_level": "OFF", "output_level": "PROMPT", **levels})
    monkeypatch.setattr(settings, "get_settings", lambda: values)
    return logger.get_shared_logger(_UNSEEN_LOGGER_NAME)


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
def test_the_logger_takes_what_one_of_its_handlers_takes(
    monkeypatch, queued, log_level, output_level, lowest
):
    log = _unseen_logger(monkeypatch, log_level=log_level, output_level=output_level)
    assert log.isEnabledFor(lowest)
    assert not log.isEnabledFor(lowest - 1)


def test_the_queue_gets_only_what_the_file_takes(monkeypatch, queued):
    log = _unseen_logger(monkeypatch, log_level="LOW", output_level="DEBUG")
    log.debug("only on the screen")
    log.warning("in the file")
    assert [queued.get_nowait().message for _ in range(queued.qsize())] == ["in the file"]
