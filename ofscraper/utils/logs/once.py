"""Log a note once per run, for notes that would otherwise repeat for every
media item and say nothing new after the first time."""

import logging
import threading

_said: set[str] = set()
_lock = threading.Lock()


def log_once(logger: logging.Logger, level: int, message: str) -> None:
    """Log ``message`` the first time it's asked for; later calls do nothing.

    Keyed by the message itself, so use it only for fixed notes (a handful
    per run), never for lines that carry a media or post id.
    """
    with _lock:
        if message in _said:
            return
        _said.add(message)
    logger.log(level, message, stacklevel=2)


def forget() -> None:
    """Let every note be logged again, as at the start of a run."""
    with _lock:
        _said.clear()
