"""``ofscraper run NAME [OPTIONS]``: a run with a preset from config.json.

A preset under ``presets`` in config.json names options of the main program,
e.g. ``{"daily": {"actions": ["download"], "posts": ["timeline"]}}``. It is
turned into the command line those options make, followed by OPTIONS, and
the run starts as usual from that command line, so every check of the options
still applies. An option in OPTIONS replaces the preset's value for it.
"""

import json
import sys

import click

import ofscraper.utils.config.data as config_data
import ofscraper.utils.config.file as config_file
import ofscraper.utils.encoding as encoding
import ofscraper.utils.paths.common as common_paths

USAGE = """usage: ofscraper run NAME [OPTIONS]
       ofscraper run --list [--config PATH]

Runs ofscraper with the options of the preset NAME, from "presets" in
config.json. OPTIONS are any of ofscraper's own and win over the preset's."""

USAGE_ERROR = 2


class PresetError(ValueError):
    pass


def _program():
    from ofscraper.utils.args.parse.commands.main import program

    return program


_CONFIG_ONE_WAY_FLAGS = frozenset({"no_auto_resume", "no_cache", "no_api_cache"})


def _options():
    """{key: option} for the main program: a key is the option's name in the
    args (block_ads) or one of its long names without the dashes, with _ for
    - (mediatype, truncate)."""
    out = {}
    for param in _program().params:
        if not isinstance(param, click.Option):
            continue
        for opt in (*param.opts, *param.secondary_opts):
            if opt.startswith("--"):
                out.setdefault(opt[2:].replace("-", "_"), param)
        out[param.name] = param
    return out


def _option(options, key):
    """the option a preset key names: block_ads or block-ads"""
    return options.get(key) or options.get(str(key).replace("-", "_"))


def _is_secondary(param, key):
    """True when key names one of param's secondary_opts (e.g. truncate or no-nfo)."""
    norm = str(key).replace("-", "_")
    return any(opt[2:].replace("-", "_") == norm for opt in param.secondary_opts if opt.startswith("--"))


def _groups():
    """{option name: names given together}: a range option such as --size
    and the pair it fills (its ``fills``, e.g. size_min and size_max)"""
    groups = {}
    for param in _program().params:
        members = {param.name, *(getattr(param, "fills", ()) or ())}
        if len(members) > 1:
            for member in members:
                groups.setdefault(member, set()).update(members)
    return groups


def warnings(name, preset):
    """a line for each key the preset can't apply: false for a config-backed
    flag that still has no positive counterpart, leaving it to config.json"""
    options = _options()
    out = []
    for key, value in preset.items():
        param = _option(options, key)
        if (
            value is False
            and param is not None
            and param.is_flag
            and not param.secondary_opts
            and param.name in _CONFIG_ONE_WAY_FLAGS
        ):
            out.append(f'preset "{name}": "{key}": false can\'t turn this flag off; config.json decides')
    return out


def _long(opts):
    longs = [o for o in opts if o.startswith("--")]
    return (longs or opts)[0]


def _value_tokens(opt, value):
    value = json.dumps(value) if isinstance(value, (dict, list)) else str(value)
    return [f"{opt}={value}"] if opt.startswith("--") else [opt, value]


def _tokens(name, key, param, value):
    """the command-line words that give param value"""
    where = f'preset "{name}": "{key}"'
    if value is None:
        return []
    if param.is_flag and not param.count:
        if not isinstance(value, bool):
            raise PresetError(f"{where} is a flag: give true or false")
        effective = (not value) if _is_secondary(param, key) else value
        if effective:
            return [_long(param.opts)]
        return [_long(param.secondary_opts)] if param.secondary_opts else []
    if param.count:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise PresetError(f"{where} is a count: give a whole number")
        return [_long(param.opts)] * value
    opt = _long(param.opts)
    if param.multiple:
        items = value if isinstance(value, list) else [value]
        return [token for item in items for token in _value_tokens(opt, item)]
    if isinstance(value, list):
        raise PresetError(f"{where} takes one value, not a list")
    return _value_tokens(opt, value)


def preset_argv(name, preset):
    """the command line preset NAME makes. Raises PresetError for a key that
    isn't an option, or a value the option can't take."""
    options = _options()
    argv = []
    for key, value in preset.items():
        param = _option(options, key)
        if param is None:
            raise PresetError(
                f'preset "{name}": "{key}" isn\'t an option of ofscraper. Keys are'
                " option names without the dashes: block_ads or block-ads for"
                " --block-ads (ofscraper --help lists them)"
            )
        if param.name == "config":
            # the preset is read from a config.json, so it can't pick another
            raise PresetError(
                f'preset "{name}": "{key}" can\'t be set in a preset; pass --config on the command line'
            )
        argv.extend(_tokens(name, key, param, value))
    return argv


def _given(argv):
    """{option name: value} for the options argv gives, as the main program
    reads them, or {} when it can't read them (the run then says why)"""
    program = _program()
    ctx = click.Context(program, resilient_parsing=True)
    try:
        opts, _args, _order = program.make_parser(ctx).parse_args(list(argv))
    except click.ClickException:
        return {}
    return opts


def _set_mirrors(values):
    """the names of the options that set what the --set values set"""
    import ofscraper.utils.config.overrides as overrides

    out = set()
    for text in values or ():
        path = overrides.known_path(str(text).partition("=")[0].strip(), overrides.MIRRORS)
        out.update(overrides.MIRRORS.get(path, ()))
    return out


def resolve(name, presets, extra):
    """the command line for ``run NAME EXTRA``: the preset's options that
    EXTRA doesn't give, then EXTRA. A range option and the pair it fills
    count as one: EXTRA giving either replaces the preset's values for both."""
    if name not in presets:
        there = ", ".join(sorted(presets)) or "none"
        raise PresetError(f'no preset named "{name}" in config.json (presets: {there})')
    preset = presets[name]
    preset_argv(name, preset)  # every key is checked, also the ones replaced
    given_values = _given(extra)
    given, options, groups = set(given_values), _options(), _groups()
    replaced = given.union(*(groups.get(n, ()) for n in given))
    # --set in EXTRA also replaces the preset's option for the same setting.
    # The preset's own --set values are kept, before EXTRA's, so for a key
    # given in both the last one wins.
    replaced |= _set_mirrors(given_values.get("config_set"))
    replaced.discard("config_set")
    kept = {}
    for key, value in preset.items():
        param = _option(options, key)
        if param.name in replaced:
            continue
        ends = getattr(param, "fills", ())
        parts = str(value).split("..")
        if any(end in replaced for end in ends) and len(parts) == len(ends):
            # a --set of one end of the preset's range (file_size_max for
            # size): the other end is kept, as its own option
            kept.update(
                (end, part.strip()) for end, part in zip(ends, parts, strict=True) if end not in replaced and part.strip()
            )
            continue
        kept[key] = value
    return [*preset_argv(name, kept), *extra]


def load_presets(config_arg=None):
    """the presets in the config.json --config config_arg names; {} when
    there's no such file"""
    path = common_paths.config_path_for(config_arg)
    if not path.is_file():
        return {}
    config = config_file.unwrap(config_file.json_loads(encoding.read_text_file(path)))
    return config_data.get_presets(config=config)


def _list(presets):
    if not presets:
        print('No presets. Add them under "presets" in config.json.')
        return
    for name in sorted(presets):
        try:
            line = " ".join(preset_argv(name, presets[name]))
        except PresetError as e:
            line = f"(can't be run: {e})"
        print(f"{name}: {line}")
        for warning in warnings(name, presets[name]):
            print(f"  warning: {warning}")


def main(argv, start):
    """``ofscraper run`` with argv (what follows ``run``). start() runs the
    scraper from sys.argv. Returns an exit code, or what start returns."""
    argv = list(argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(USAGE)
        return 0 if argv else USAGE_ERROR
    name, extra = argv[0], argv[1:]
    try:
        presets = load_presets(_given(extra).get("config"))
        if name == "--list":
            _list(presets)
            return 0
        resolved = resolve(name, presets, extra)
    except (PresetError, OSError, ValueError) as e:
        print(f"ofscraper run: {e}", file=sys.stderr)
        return USAGE_ERROR
    for warning in warnings(name, presets[name]):
        print(f"ofscraper run: warning: {warning}", file=sys.stderr)
    saved = sys.argv
    # the run, and the processes it starts, read their options from sys.argv
    sys.argv = [saved[0], *resolved]
    try:
        return start()
    finally:
        sys.argv = saved
