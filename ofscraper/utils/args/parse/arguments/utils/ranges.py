"""MIN..MAX options (--size, --length, --date) that fill a pair of older options.

Each end is converted by the older option's own type, so ``--size 1mb..2gb``
gives exactly what ``--size-min 1mb --size-max 2gb`` gives. A left-out end
stays unset, as when its option isn't given. Click handles options in the
order they're typed, so the check that a range isn't given with one of its
own options runs both in the range's callback and in each end's callback.
"""

import cloup as click
from click.core import ParameterSource

_KEY = "ofscraper.ranges"
_GIVEN = (ParameterSource.COMMANDLINE, ParameterSource.ENVIRONMENT)


def _ranges(ctx):
    # ctx.meta is shared with subcommands, so key by command too
    return ctx.meta.setdefault(_KEY, {}).setdefault(ctx.command, {})


def _flag(ctx, name):
    for param in ctx.command.params:
        if param.name == name:
            longs = [o for o in param.opts if o.startswith("--")]
            return param, (longs or param.opts)[0]
    raise LookupError(name)


def _conflict(ctx, range_name, end_name):
    _, range_flag = _flag(ctx, range_name)
    _, end_flag = _flag(ctx, end_name)
    raise click.UsageError(f"{range_flag} can't be used with {end_flag}", ctx=ctx)


class RangeOption(click.Option):
    """A range option. ``fills`` names the two params it sets, low end
    first, so code that merges options from elsewhere (presets) can treat
    the range and its own options as one setting."""

    def __init__(self, *args, fills, **kwargs):
        super().__init__(*args, **kwargs)
        self.fills = tuple(fills)


def range_option(name, low, high, text, bigger="is bigger than", no_limit=None, last_end=None):
    """A ``--name MIN..MAX`` option setting the ``low`` and ``high`` params.

    ``bigger`` words the error for a range whose ends are the wrong way round.
    ``no_limit`` is a high end that means no maximum (0 for sizes and
    lengths), so ``MIN..0`` sets a minimum and clears the config's maximum.
    ``last_end(text, value)`` gives the value the high end stands for, from
    what was typed and what the high option made of it.
    """

    def callback(ctx, param, value):
        if value is None:
            return None
        for end in (low, high):
            if ctx.get_parameter_source(end) in _GIVEN:
                _conflict(ctx, name, end)
        parts = value.split("..")
        if len(parts) != 2 or not any(p.strip() for p in parts):
            raise click.BadParameter(
                f"{value!r} isn't a range. Use MIN..MAX, MIN.. or ..MAX", ctx, param
            )
        bounds = {}
        for end, part in zip((low, high), parts, strict=True):
            part = part.strip()
            end_param, _ = _flag(ctx, end)
            bounds[end] = end_param.type.convert(part, param, ctx) if part else None
        if last_end and bounds[high] is not None:
            bounds[high] = last_end(parts[1].strip(), bounds[high])
        if None not in bounds.values() and bounds[high] != no_limit and bounds[low] > bounds[high]:
            first, last = (p.strip() for p in parts)
            raise click.BadParameter(f"{first} {bigger} {last}", ctx, param)
        _ranges(ctx)[name] = bounds
        return None

    return click.option(
        f"--{name}",
        name,
        cls=RangeOption,
        fills=(low, high),
        metavar="MIN..MAX",
        help=text,
        expose_value=False,
        callback=callback,
    )


def range_end(range_name, callback=None):
    """The callback for one end of a range: its value from the range when
    the range is given, an error when both are."""

    def end_callback(ctx, param, value):
        bounds = _ranges(ctx).get(range_name)
        if bounds is not None:
            if ctx.get_parameter_source(param.name) in _GIVEN:
                _conflict(ctx, range_name, param.name)
            value = bounds[param.name]
        return callback(ctx, param, value) if callback else value

    return end_callback
