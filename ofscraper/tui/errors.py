"""Get errors raised inside a Textual screen into the log."""

from __future__ import annotations

import logging
import traceback

log = logging.getLogger("shared")


def _log_error(message: str, error: BaseException) -> None:
    # like ofscraper.utils.logs.outside: one line, then the traceback at its own level
    log.error(f"{message}: {type(error).__name__}: {error}")
    getattr(log, "traceback_", log.debug)("".join(traceback.format_exception(error)))


def log_unexpected(action: str, error: BaseException) -> str:
    """Log ``error`` with its traceback and return a one-line status for the screen."""
    _log_error(f"{action} failed", error)
    return f"{action} failed: {type(error).__name__}: {error}. The details are in the log."


class LogCrashesMixin:
    """Put a crash's traceback in the log before Textual closes the app.

    Textual catches an error raised inside the app, closes it and prints the
    traceback to the terminal only, so the log showed nothing but the exit.
    List this before ``App`` in the bases.
    """

    def _handle_exception(self, error: Exception) -> None:
        _log_error("The screen closed after an error", error)
        super()._handle_exception(error)
