import datetime
import json
import logging

from ofscraper.utils.logs.classes.classes import LogFileFormatter


class JsonFormatter(LogFileFormatter):
    """One JSON object per line, with the same text as in the plain log file."""

    def __init__(self, profile):
        super().__init__()
        self._profile = profile

    def format(self, record: logging.LogRecord) -> str:
        time = datetime.datetime.fromtimestamp(record.created).astimezone()
        line = json.dumps(
            {
                "time": time.isoformat(timespec="milliseconds"),
                "run": getattr(record, "run", None),
                "profile": self._profile,
                "pid": record.process,
                "level": record.levelname.rstrip("_"),
                "logger": record.name,
                "module": record.module,
                "function": record.funcName,
                "line": record.lineno,
                # with the traceback: the queue has added it to the message
                "message": self._filter(record.getMessage()),
            },
            ensure_ascii=False,
        )
        # JSON allows these as they are, but some programs end a line there
        return line.replace("\x85", "\\u0085").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
