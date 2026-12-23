"""What isn't logged with the app's own logger: warnings of Python and of the
libraries, and an error that ends a background thread."""

import logging
import threading
import traceback
from logging.handlers import QueueHandler

import ofscraper.utils.logs.utils.level as log_helpers
import ofscraper.utils.settings as settings

_handler = None
_hook_before = None


def log_outside():
    """Write these to the log file as well. Without this they are printed over
    the live screen, or lost. Only from WARNING up: the libraries' other lines
    are about every request. What the file wouldn't have at its level is left to
    Python, which prints it."""
    global _handler, _hook_before
    leave_outside()
    handler = next(
        (h for h in logging.getLogger("shared").handlers if isinstance(h, QueueHandler)), None
    )
    level = log_helpers.getNumber(settings.get_settings().log_level)
    if handler is None or level > logging.ERROR:
        return
    _hook_before, threading.excepthook = threading.excepthook, _thread_stopped
    if level > logging.WARNING:
        return
    _handler = handler
    # the libraries' loggers all pass their lines on to the root logger, whose
    # own level is WARNING
    logging.getLogger().addHandler(_handler)
    logging.captureWarnings(True)


def leave_outside():
    """Back to how Python shows them, for when the log is closed."""
    global _handler, _hook_before
    if _hook_before is not None:
        threading.excepthook, _hook_before = _hook_before, None
    if _handler is not None:
        logging.getLogger().removeHandler(_handler)
        logging.captureWarnings(False)
        _handler = None


def _thread_stopped(args):
    if issubclass(args.exc_type, SystemExit):
        return
    log = logging.getLogger("shared")
    name = args.thread.name if args.thread else "unknown"
    log.error(f"A background thread stopped ({name}): {args.exc_type.__name__}: {args.exc_value}")
    log.traceback_(
        "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
    )
