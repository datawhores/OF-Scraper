import json
import logging
import os

import yaml
from dotenv import dotenv_values, find_dotenv
from dotenv.variables import parse_variables

log = logging.getLogger("shared")


def _env_text(key, value):
    """
    Objects and lists are stored as JSON so settings that expect JSON can
    parse them; str() would give Python syntax. YAML-only types inside them
    (dates, sets, binary) become text, and anything json can't write at all,
    such as a list that contains itself, keeps the old str() form.
    """
    if isinstance(value, (dict, list)):
        try:
            return json.dumps(value, default=str)
        except (TypeError, ValueError) as e:
            log.warning(
                f"{key}: couldn't store the value as JSON ({e}), "
                "stored as Python text instead"
            )
    return str(value)


def _dotenv(path, earlier, base):
    """A .env file's values, with ${VAR} filled in as load_dotenv would after
    the earlier files were applied: from the file, then those, then the
    environment as it is without the last load's values (base)."""
    values = {}
    for key, value in dotenv_values(dotenv_path=path, interpolate=False).items():
        if value is not None:
            env = {**base, **earlier, **values}
            value = "".join(atom.resolve(env) for atom in parse_variables(value))
        values[key] = value
    return values


# {key: (value before this loader set it, value it set)}, from the last load
_overrides = {}


def _startup_profile():
    """Active profile read from CLI args or config.json without acquiring
    settings._init_lock (load_env_files runs inside setup_settings)."""
    import ofscraper.utils.profiles.data as profile_data
    import ofscraper.utils.profiles.tools as tools
    import ofscraper.utils.settings as settings

    raw = (
        getattr(settings.get_args(), "profile", None)
        or profile_data.get_current_config_profile()
    )
    return tools.profile_name_fixer(raw) if raw else ""


def load_env_files(values: list[str] | None):
    """Apply the local .env, then each file in values in order: later ones win.

    Every file is read before anything changes, so a file that can't be
    read leaves the environment as the last load left it. A value set on an
    earlier load that no file sets now goes back to what it was, unless
    something else changed it since.
    """
    global _overrides
    # still as the last load left them: those are this loader's to change
    previous = {
        key: pair for key, pair in _overrides.items() if os.environ.get(key) == pair[1]
    }
    # ${VAR} is filled in from the environment without those values, so a
    # removed file's value isn't used and loading the same files twice gives
    # the same result. os.environ itself is left alone until every file is read.
    base = dict(os.environ)
    for key, (original, _applied) in previous.items():
        if original is None:
            base.pop(key, None)
        else:
            base[key] = original
    local = find_dotenv()
    merged = {
        key: value
        for key, value in (_dotenv(local, {}, base) if local else {}).items()
        # a bare KEY line in the local .env sets nothing, as load_dotenv does
        if value is not None
    }
    merged.update(_read_files(values or [], merged, base))

    current = {}
    for key, text in merged.items():
        original = previous[key][0] if key in previous else os.environ.get(key)
        os.environ[key] = text
        current[key] = (original, text)
    for key, (original, _applied) in previous.items():
        if key in current:
            continue
        if original is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = original
    _overrides = current


def _read_files(values, local, base):
    """{key: text} from the files, in order; nothing is applied."""
    import ofscraper.utils.paths.common as common_paths

    merged = {}
    profile = None
    for value in values:
        if not value:
            continue

        value = str(value)
        if "{" in value and profile is None:
            profile = _startup_profile()
        expanded = common_paths.expand_config_path(value, profile=profile)
        if not expanded:
            continue
        file_path = os.path.abspath(expanded)
        file_extension = os.path.splitext(file_path)[1].lower()

        try:
            data = None
            if file_extension == ".env":
                data = _dotenv(file_path, {**local, **merged}, base)
            elif file_extension in (".yaml", ".yml"):
                with open(file_path, "r", encoding="utf-8") as f:
                    data = yaml.safe_load(f)
                    if not isinstance(data, dict):
                        raise ValueError(
                            "YAML file must contain a dictionary/map at the top level."
                        )
            elif file_extension == ".json":
                with open(file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if not isinstance(data, dict):
                        raise ValueError(
                            "JSON file must contain a dictionary/object at the top level."
                        )
            else:
                # Default to .env format if extension is unknown or missing
                data = _dotenv(file_path, {**local, **merged}, base)

            if data:
                merged.update({str(k): _env_text(k, v) for k, v in data.items()})
                log.info(
                    f"Successfully loaded environment variables from '{file_path}'"
                )

        except FileNotFoundError:
            # Let the caller handle this exception
            log.info(f"Environment file not found: '{file_path}'")
            raise
        except (json.JSONDecodeError, yaml.YAMLError, ValueError) as e:
            # Raise a new, more informative error that includes the file path
            log.info(f"Error parsing environment file '{file_path}': {e}")
            raise ValueError(
                f"Error parsing environment file '{file_path}': {e}"
            ) from e
        except Exception as e:
            # Catch any other unexpected errors and add context before raising
            log.info(f"An unexpected error occurred while loading '{file_path}': {e}")
            raise RuntimeError(
                f"An unexpected error occurred while loading '{file_path}': {e}"
            ) from e
    return merged
