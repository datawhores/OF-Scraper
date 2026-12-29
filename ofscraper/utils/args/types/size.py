import cloup as click
from humanfriendly import InvalidSize, parse_size


class SizeType(click.ParamType):
    """A size in bytes, or human-readable such as 500MB, read by humanfriendly."""

    name = "size"

    def convert(self, value, param, ctx):
        if isinstance(value, bool):
            # bool is an int subclass; True isn't a size of 1 byte
            self.fail(f"{value!r} isn't a size such as 500MB", param, ctx)
        if isinstance(value, int):
            return value
        try:
            return parse_size(value)
        except InvalidSize:
            # InvalidSize isn't a ValueError, so click would show a traceback
            self.fail(f"{value!r} isn't a size such as 500MB", param, ctx)
