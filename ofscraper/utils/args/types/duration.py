import re
from decimal import Decimal

import cloup as click

_UNITS = {
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
}
_PART = re.compile(r"\s*(\d+(?:\.\d+)?)\s*([a-z]+)\s*", re.ASCII)


class DurationType(click.ParamType):
    """A length in whole seconds: a number of seconds (90), or a duration
    such as 30s, 10m, 1h30m or 2 minutes."""

    name = "duration"

    def convert(self, value, param, ctx):
        if isinstance(value, bool):
            # bool is an int subclass; True isn't a length of 1 second
            self.fail(f"{value!r} isn't a length such as 90 or 1m30s", param, ctx)
        if isinstance(value, int):
            if value < 0:
                self.fail(f"{value} is below 0", param, ctx)
            return value
        text = str(value).strip().lower()
        if text.isascii() and text.isdigit():
            return int(text)
        total, end = Decimal(0), 0
        for match in _PART.finditer(text):
            if match.start() != end or match.group(2) not in _UNITS:
                break
            total += Decimal(match.group(1)) * _UNITS[match.group(2)]
            end = match.end()
        else:
            if end == len(text) and end and total == int(total):
                return int(total)
        self.fail(f"{value!r} isn't a length in whole seconds, such as 90, 30s, 10m or 1h30m", param, ctx)
