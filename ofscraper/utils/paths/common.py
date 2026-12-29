import os
import pathlib
import re

import ofscraper.utils.config.data as data
import ofscraper.utils.config.utils.wrapper as config_wrapper
import ofscraper.utils.dates as dates_manager
import ofscraper.utils.of_env.of_env as env_attr
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.profiles.data as profile_data
import ofscraper.utils.profiles.tools as tools
import ofscraper.utils.settings as settings


def getcachepath():
    profile = get_profile_path()
    name = "cache_json" if data.cache_mode_helper() == "json" else "cache_sql"
    path = profile / f"{name}"
    path = pathlib.Path(os.path.normpath(path))
    import ofscraper.utils.dry_run as dry_run

    if dry_run.active():
        # a dry run reads and writes a throwaway copy (utils/dry_run.py)
        return dry_run.redirect(path, folder=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def get_auth_file():
    return get_profile_path() / env_attr.getattr("authFile")


def get_username():
    return pathlib.Path.home().name


def get_config_home():
    return get_config_path().parent


def get_config_path():
    return config_path_for(settings.get_args().config)


def config_path_for(configPath):
    """The config.json a run given --config configPath (or none) reads"""
    defaultPath = (
        pathlib.Path.home()
        / of_env.getattr("configPath")
        / of_env.getattr("configFile")
    )
    ofscraperHome = pathlib.Path.home() / of_env.getattr("configPath")

    if configPath is None or configPath == "":
        return defaultPath
    configPath = pathlib.Path(configPath)
    # check if path exists
    if configPath.is_file():
        return configPath
    elif configPath.is_dir():
        return configPath / of_env.getattr("configFile")
    # enforce that configpath needs some extension
    elif configPath.suffix == "":
        return configPath / of_env.getattr("configFile")

    elif str(configPath.parent) == ".":
        return ofscraperHome / configPath
    return configPath


def getlogpath():
    path = None
    # the profile this run uses (--profile), not only the one in the config:
    # two profiles at once would otherwise write to one file
    profile = profile_data.get_active_profile()
    if data.get_rotate_logs():
        path = (
            get_log_folder()
            / f'{profile}_{dates_manager.getLogDate().get("day")}'
            / f'ofscraper_{profile}_{dates_manager.getLogDate().get("now")}.log'
        )
    else:
        path = (
            get_log_folder()
            / f'ofscraper_{profile}_{dates_manager.getLogDate().get("day")}.log'
        )
    path = pathlib.Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def get_log_folder():
    return get_config_home() / "logging"


def get_profile_path(name=None):
    """
    Determines the correct profile path based on a priority order.
    """
    profile_name = (
        name
        or settings.get_settings().profile
        or profile_data.get_current_config_profile()
    )
    profile = get_config_home() / profile_name
    # Sanitize and return the final path, matching the original function's behavior
    return pathlib.Path(tools.profile_name_fixer(str(profile)))


_CONFIG_PATH_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def expand_config_path(
    value,
    *,
    config=None,
    config_path=None,
    profile=None,
    include_save_location=True,
):
    """Expand path placeholders and a leading ``~`` in a config file/folder path.

    Supports ``{configpath}`` / ``{config_path}``, ``{profile}``,
    ``{home_directory}`` / ``{homedirectory}`` / ``{home}``, and (when
    ``include_save_location`` is True) ``{save_location}`` / ``{savelocation}``
    / ``{root}``, plus a leading ``~``. Unknown ``{...}`` tokens are left
    untouched so literal braces in a path never raise, and a path with nothing
    to expand comes back as it was written.
    """
    text = written = str(value or "").strip()
    if not text:
        return ""
    if "{" in text:
        values = {}

        def _get_var(key):
            if key in values:
                return values[key]
            if key in ("config_path", "configpath"):
                val = config_path if config_path is not None else get_config_home()
            elif key == "profile":
                val = (
                    profile
                    if profile is not None
                    else profile_data.get_active_profile()
                )
            elif key in ("home_directory", "homedirectory", "home"):
                val = pathlib.Path.home()
            elif include_save_location and key in (
                "save_location",
                "savelocation",
                "root",
            ):
                if config_path is None and profile is None:
                    val = get_save_location(config=config)
                else:
                    val = get_save_location(
                        config=config, config_path=config_path, profile=profile
                    )
            else:
                return None
            values[key] = str(val)
            return values[key]

        def _replace(match):
            resolved = _get_var(match.group(1))
            return match.group(0) if resolved is None else resolved

        text = _CONFIG_PATH_PLACEHOLDER_RE.sub(_replace, text)

    if text == "~":
        text = str(pathlib.Path.home())
    elif text.startswith(("~/", "~\\")):
        text = str(pathlib.Path.home()) + text[1:]
    else:
        text = os.path.expanduser(text)

    return text if text == written else os.path.normpath(text)


def get_save_location(config=None, *, raw=False, config_path=None, profile=None):
    if config is False:
        return of_env.getattr("SAVE_PATH_DEFAULT")
    config = config or config_wrapper.current_config()
    value = data.strip_path_quotes(
        data._first(config, "save_location", "file_options.save_location")
        or of_env.getattr("SAVE_PATH_DEFAULT")
    )
    if raw:
        return value
    return expand_config_path(
        value,
        config=config,
        config_path=config_path,
        profile=profile,
        include_save_location=False,
    )


def get_save_locations(config=None, *, config_path=None, profile=None):
    """{setting: folder} for every folder files are saved under: the save
    location, then each live_options, type_options and creator_options
    save_location set (only the type_options entries downloads use)"""
    from ofscraper.utils.config.naming_check import used_type_options

    if config is None:
        config = config_wrapper.current_config()
    out = {
        "file_options.save_location": get_save_location(
            config, config_path=config_path, profile=profile
        )
    }
    overrides = {"live_options.save_location": data.get_live_save_location(config=config)}
    overrides.update(
        (f"type_options.{name}.save_location", section.get("save_location"))
        for name, section in used_type_options(config=config).items()
    )
    overrides.update(
        (f"creator_options.{name}.save_location", section.get("save_location"))
        for name, section in data.get_creator_options(config=config).items()
    )
    out.update(
        (
            k,
            expand_config_path(
                v, config=config, config_path=config_path, profile=profile
            ),
        )
        for k, v in overrides.items()
        if isinstance(v, str) and v.strip()
    )
    return out


def get_config_folder():
    out = get_config_path().parent
    out.mkdir(exist_ok=True, parents=True)
    return out
