import atexit
import logging
import queue
import threading
from logging.handlers import QueueListener

from humanfriendly import InvalidSize, parse_size

import ofscraper.utils.config.data as config_data
import ofscraper.utils.logs.classes.classes as log_class
import ofscraper.utils.logs.utils.level as log_helpers
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.paths.common as common_paths
import ofscraper.utils.profiles.data as profile_data
import ofscraper.utils.settings as settings
from ofscraper.utils.logs.classes.handlers.discord import DiscordHandler
from ofscraper.utils.logs.classes.handlers.file import (
    RunQueueHandler,
    SizedFileHandler,
    new_run,
)
from ofscraper.utils.logs.classes.json_lines import JsonFormatter

# --- ONE GLOBAL QUEUE FOR ALL LOGGERS ---
global_log_queue = queue.Queue()
log_queue_listener = None

# One for all loggers: each has a thread and a session of its own
discord_handler = None
DISCORD_LOGGERS = ("shared", "ofscraper_download", "db")

# For the two above: a run ends in one thread while a daemon pass can begin in another
_lock = threading.RLock()


def _shared_discord_handler():
    """The handler that sends to the webhook in the config, made once. With
    another webhook, a new one takes its place in every logger."""
    global discord_handler
    with _lock:
        old = discord_handler
        if old is not None and old.sends_to(config_data.get_discord()):
            return old
        discord_handler = new = DiscordHandler()
        if old is not None:
            new.setLevel(old.level)
            new.setFormatter(old.formatter)
            _replace_discord(old, new)
    if old is not None:
        old.close()
    return new


def _replace_discord(old, new=None):
    for name in DISCORD_LOGGERS:
        log = logging.getLogger(name)
        if old in log.handlers:
            log.removeHandler(old)
            if new is not None:
                log.addHandler(new)


def stop_discord():
    """Send what is still queued, and stop sending."""
    global discord_handler
    with _lock:
        old, discord_handler = discord_handler, None
        if old is not None:
            _replace_discord(old)
    if old is not None:
        old.close()


def _max_size():
    value = str(of_env.getattr("LOG_MAX_SIZE") or 0)
    try:
        return parse_size(value)
    except InvalidSize:
        logging.getLogger("shared").warning(
            f"LOG_MAX_SIZE is '{value}', which isn't a size such as 50MB: the log file has no limit"
        )
        return 0


def _open_log_file(formatter):
    log_path = common_paths.getlogpath()
    fh = SizedFileHandler(log_path, _max_size())
    fh.setLevel(log_helpers.getLevel(settings.get_settings().log_level))
    fh.setFormatter(formatter)
    return fh


def _start_listener(file_handler):
    global log_queue_listener
    log_queue_listener = QueueListener(
        global_log_queue, file_handler, respect_handler_level=True
    )
    log_queue_listener.start()


def stop_log_file():
    """Write what is still queued, and close the log file."""
    global log_queue_listener
    with _lock:
        if not log_queue_listener:
            return
        listener, log_queue_listener = log_queue_listener, None
        listener.stop()
        # stop() flushes but leaves the handlers (and the log file) open
        for handler in listener.handlers:
            handler.close()


# A run that ends without gracefulClose() (a crash, a second Ctrl+C) lost the
# lines that were still queued
atexit.register(stop_log_file)


def next_log_file():
    """Go on in the file getlogpath() names now, if that's another one: a
    daemon pass has its own. Lines logged meanwhile wait in the queue."""
    with _lock:
        _next_log_file()


def _next_log_file():
    if not log_queue_listener:
        return
    try:
        file_handler = _open_log_file(log_queue_listener.handlers[0].formatter)
    except OSError as E:
        logging.getLogger("shared").warning(f"Couldn't start a new log file, using the last one: {E}")
        new_run()
        return
    if any(
        getattr(handler, "baseFilename", None) == file_handler.baseFilename
        for handler in log_queue_listener.handlers
    ):
        file_handler.close()
        new_run()
        return
    stop_log_file()
    new_run()
    _start_listener(file_handler)


def add_other_handler(log, clear=True):
    if clear:
        for handler in list(log.handlers):
            if handler is not discord_handler:
                handler.close()
        log.handlers.clear()

    # "\[" as the line is read as Rich markup once: that would leave out the brackets and what's in them
    format = r"%(asctime)s %(levelname)-10s \[%(module)s.%(funcName)s:%(lineno)d] %(message)s"
    log.setLevel(1)
    # the root logger has the file's handler too (outside.py): a line would be there twice
    log.propagate = False
    log_helpers.addtraceback()
    log_helpers.addtrace()

    # --- Discord Handler: only when there is somewhere to send to ---
    discord_level = settings.get_settings().discord_level
    if discord_level != "OFF" and config_data.get_discord():
        cord = _shared_discord_handler()
        cord.setLevel(log_helpers.getLevel(discord_level))
        cord.setFormatter(log_class.DiscordFormatter("%(message)s"))
        log.addHandler(cord)
    else:
        stop_discord()  # it can have been on before

    # --- File Logging (Non-Blocking Queue Setup) ---
    if settings.get_settings().log_level != "OFF":
        # All loggers now push to the exact same global queue
        queue_handler = RunQueueHandler(global_log_queue)
        # what the file won't take isn't copied into the queue either
        queue_handler.setLevel(log_helpers.getLevel(settings.get_settings().log_level))
        log.addHandler(queue_handler)

        # Only start the background listener if it isn't already running
        if not log_queue_listener:
            if str(of_env.getattr("LOG_FORMAT")).strip().lower() == "json":
                formatter = JsonFormatter(profile_data.get_active_profile())
            else:
                if not config_data.get_rotate_logs():
                    # the day's runs share the file: say which one each line is from
                    format = format.replace("%(levelname)", "%(run)s %(levelname)", 1)
                formatter = log_class.LogFileFormatter(format, "%Y-%m-%d %H:%M:%S")
            new_run()
            _start_listener(_open_log_file(formatter))

    return log
