r"""

 _______  _______         _______  _______  _______  _______  _______  _______  _______
(  ___  )(  ____ \       (  ____ \(  ____ \(  ____ )(  ___  )(  ____ )(  ____ \(  ____ )
| (   ) || (    \/       | (    \/| (    \/| (    )|| (   ) || (    )|| (    \/| (    )|
| |   | || (__     _____ | (_____ | |      | (____)|| (___) || (____)|| (__    | (____)|
| |   | ||  __)   (_____)(_____  )| |      |     __)|  ___  ||  _____)|  __)   |     __)
| |   | || (                   ) || |      | (\ (   | (   ) || (      | (      | (\ (
| (___) || )             /\____) || (____/\| ) \ \__| )   ( || )      | (____/\| ) \ \__
(_______)|/              \_______)(_______/|/   \__/|/     \||/       (_______/|/   \__/

"""

import logging

import ofscraper.utils.config.file as config_file
import ofscraper.utils.config.schema as schema
import ofscraper.utils.config.utils.context as config_context
import ofscraper.utils.console as console_

console = console_.get_shared_console()
log = logging.getLogger("shared")
config = None


def read_config(update=True):
    global config
    if config:
        return config
    while True:
        with config_context.config_context():
            config = config_file.open_config()
            if update and schema.config_diff(config):
                config = config_file.auto_update_config(config)
            if config.get("config"):
                config = config["config"]
            return config


def update_config(field: str, value):
    global config
    current = config_file.unwrap(config_file.open_config())
    updated = schema.get_current_config_schema({**current, field: value})
    config_file.write_config(updated)
    config = updated
    return config


def update_config_full(config_, updated_config):
    """Merge updated_config into config_ (config.json as just read), save it,
    and make it the config read_config() returns."""
    global config
    updated = {**config_file.unwrap(config_), **config_file.unwrap(updated_config)}
    config_file.write_config(updated)
    config = updated
    return config
