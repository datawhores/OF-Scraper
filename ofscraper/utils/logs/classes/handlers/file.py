import logging
import pathlib
import secrets
from logging.handlers import QueueHandler

_run = None


def new_run():
    """A new ID for the lines from here on: a run, or a daemon's next pass."""
    global _run
    _run = secrets.token_hex(3)


def _size(path):
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


class RunQueueHandler(QueueHandler):
    """Puts a line in the log file's queue, with the ID of the run it's from."""

    def prepare(self, record):
        record = super().prepare(record)
        record.run = _run or "-"
        return record


class SizedFileHandler(logging.FileHandler):
    """A log file that goes on in <name>.2.log, <name>.3.log... once it has
    max_bytes; 0 means never. No file is renamed (Windows can't rename one that
    is open elsewhere), and all of them end in .log, so logs_expire_time
    deletes them like any other."""

    def __init__(self, path, max_bytes=0):
        self._first = pathlib.Path(path)
        self._max = max_bytes
        super().__init__(self._with_room(), encoding="utf-8", mode="a")

    def _with_room(self):
        path, number = self._first, 1
        while self._max and _size(path) >= self._max:
            number += 1
            path = self._first.with_name(f"{self._first.stem}.{number}{self._first.suffix}")
        return path

    def emit(self, record):
        super().emit(record)
        try:
            # the line is written out by now, so this is the file's size
            if self._max and self.stream and self.stream.buffer.tell() >= self._max:
                full, before = self.stream, self.baseFilename
                self.baseFilename = str(self._with_room().absolute())
                try:
                    self.stream = self._open()
                except OSError:
                    # it goes on in the full one, and tries again at the next line
                    self.baseFilename = before
                    raise
                full.close()
        except Exception:
            self.handleError(record)
