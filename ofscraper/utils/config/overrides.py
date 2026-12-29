"""``--set section.key=value``: one config.json setting changed for one run.

The values are checked and converted when the command line is read, kept in
the args, and laid over config.json each time the getters read it
(``wrapper.current_config``). The file itself is never changed:
``auto_update_config`` and ``config_diff`` read it without them
(``wrapper.file_only``).
"""

import copy
import difflib
import json

# sections whose keys are names chosen in config.json: an entry is set whole,
# as a JSON object
ENTRY_SECTIONS = ("type_options", "creator_options")
# in the file, but not read: setting them would change nothing
NOT_SETTABLE = {
    "presets": "presets are read before the run starts; use `ofscraper run NAME`",
    "advanced_options.database_url": "it isn't read; set OFSC_DATABASE_URL",
}
# numbers that config.json also takes as a size such as 1.5GB
SIZE_KEYS = frozenset(
    {
        "content_filter_options.file_size_max",
        "content_filter_options.file_size_min",
        "download_options.system_free_min",
        "performance_options.download_limit",
    }
)
TRUE = ("true", "1", "yes", "on")
FALSE = ("false", "0", "no", "off")

# the options that set the same thing as a config.json key, by key: a preset
# giving one of them gives way to a --set of the key (ofscraper run)
MIRRORS = {
    "file_options.space_replacer": ("space_replacer",),
    "file_options.textlength": ("textlength",),
    "file_options.text_type_default": ("text_type",),
    "file_options.truncation_default": ("original",),
    "cdm_options.private-key": ("private_key",),
    "cdm_options.client-id": ("client_id",),
    "cdm_options.key-mode-default": ("key_mode",),
    "advanced_options.dynamic-mode-default": ("dynamic_rules",),
    "advanced_options.downloadbars": ("downloadbars",),
    "advanced_options.default_user_list": ("userlist",),
    "advanced_options.default_black_list": ("blacklist",),
    "advanced_options.env_files": ("env_files",),
    "download_options.filter": ("mediatypes",),
    "download_options.max_post_count": ("max_count",),
    "download_options.nfo": ("nfo",),
    "download_options.auto_resume": ("no_auto_resume",),
    "discord": ("discord_level",),
    "advanced_options.cache-mode": ("no_cache", "no_api_cache"),
    "content_filter_options.block_ads": ("block_ads",),
    "content_filter_options.file_size_max": ("size_max",),
    "content_filter_options.file_size_min": ("size_min",),
    "content_filter_options.length_max": ("length_max",),
    "content_filter_options.length_min": ("length_min",),
    "performance_options.download_sems": ("download_sem",),
    "performance_options.download_limit": ("download_limit",),
    **{
        f"script_options.{name}": (name,)
        for name in (
            "after_action_script",
            "post_script",
            "alert_script",
            "naming_script",
            "after_download_script",
            "skip_download_script",
        )
    },
}


def defaults():
    """{path: built-in default} for every key --set can change"""
    import ofscraper.utils.config.schema as schema
    import ofscraper.utils.of_env.of_env as of_env

    with of_env.builtin_defaults():
        schema_ = schema.get_current_config_schema(config=False)
    out = {}
    for name, value in schema_.items():
        if name in ENTRY_SECTIONS or name in NOT_SETTABLE:
            continue
        if isinstance(value, dict):
            out.update((f"{name}.{key}", default) for key, default in value.items())
        else:
            out[name] = value
    for path in NOT_SETTABLE:
        out.pop(path, None)
    return out


def known_path(path, known):
    """path as config.json spells it: _ and - between words both work"""
    if path in known:
        return path
    section, dot, key = path.rpartition(".")
    for spelling in (key.replace("_", "-"), key.replace("-", "_")):
        if f"{section}{dot}{spelling}" in known:
            return f"{section}{dot}{spelling}"
    return None


def coerce(text, default):
    """text read as the type of default. Raises ValueError."""
    if isinstance(default, bool):
        word = text.strip().lower()
        if word in TRUE:
            return True
        if word in FALSE:
            return False
        raise ValueError(f"{text!r} isn't true or false")
    if isinstance(default, int):
        try:
            return int(text.strip())
        except ValueError:
            raise ValueError(f"{text!r} isn't a whole number") from None
    if isinstance(default, float):
        try:
            return float(text.strip())
        except ValueError:
            raise ValueError(f"{text!r} isn't a number") from None
    if isinstance(default, list):
        return [item.strip() for item in text.split(",") if item.strip()]
    if isinstance(default, dict):
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            value = None
        if not isinstance(value, dict):
            raise ValueError(f"{text!r} isn't a JSON object")
        return value
    return text


def parse(text, known=None):
    """("section.key", value) for one "section.key=value". Raises ValueError
    naming what is wrong."""
    path, eq, raw = str(text).partition("=")
    path = path.strip()
    if not eq or not path:
        raise ValueError(f"{text!r} isn't section.key=value")
    known = defaults() if known is None else known
    section, _, name = path.partition(".")
    reason = NOT_SETTABLE.get(path) or NOT_SETTABLE.get(section)
    if reason:
        raise ValueError(f"{path} can't be set: {reason}")
    if section in ENTRY_SECTIONS and name and "." not in name:
        return path, coerce(raw, {})
    found = known_path(path, known)
    if found is None:
        close = difflib.get_close_matches(path, [*known, *(f"{s}.NAME" for s in ENTRY_SECTIONS)], n=1)
        hint = f"; did you mean {close[0]}?" if close else ""
        raise ValueError(f"{path} isn't a config.json setting{hint}")
    default = known[found]
    if found in SIZE_KEYS:
        try:
            return found, coerce(raw, default)
        except ValueError:
            from humanfriendly import InvalidSize, parse_size

            try:
                parse_size(raw.strip())
            except (InvalidSize, ValueError):
                raise ValueError(f"{raw!r} isn't a size") from None
            return found, raw.strip()
    try:
        return found, coerce(raw, default)
    except ValueError as e:
        raise ValueError(f"{found}: {e}") from None


def parse_all(texts):
    """[(path, value), ...] for the --set values, in order"""
    if not texts:
        return []
    known = defaults()
    return [parse(text, known) for text in texts]


def given():
    """the --set values of this run, or [] before the command line is read"""
    import ofscraper.utils.args.globals as global_args

    return list(getattr(global_args.args, "config_set", None) or [])


def apply(config, pairs):
    """a copy of config with each (path, value) set; config itself is kept"""
    if not pairs or not isinstance(config, dict):
        return config
    config = copy.deepcopy(config)
    for path, value in pairs:
        section, dot, key = path.partition(".")
        if not dot:
            config[section] = value
            continue
        if not isinstance(config.get(section), dict):
            config[section] = {}
        config[section][key] = value
    return config
