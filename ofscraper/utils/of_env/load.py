import json
import logging
import os

import yaml
from dotenv import dotenv_values, load_dotenv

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
    """
    Loads environment variables from a list of file paths.
    Supports .env, .yaml/.yml, and .json formats.
    Later files in the list will override earlier ones for conflicting keys.

    Args:
        values (list[str] | None): A list of file paths to load.

    Raises:
        FileNotFoundError: If a specified file path does not exist.
        ValueError: If a YAML or JSON file is malformed or not a dictionary.
        Exception: For other unexpected errors during file processing.
    """
    # load local env
    load_dotenv(override=True)
    if not values:  # If no paths were provided, do nothing
        return
    import ofscraper.utils.paths.common as common_paths

    profile = None
    for value in values:
        if not value:
            continue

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
                data = dotenv_values(dotenv_path=file_path)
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
                data = dotenv_values(dotenv_path=file_path)

            if data:
                # Update os.environ, ensuring all keys and values are strings
                os.environ.update({str(k): _env_text(k, v) for k, v in data.items()})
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
