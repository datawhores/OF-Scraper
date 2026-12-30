import logging
import platform
import re
import ssl
import sys
import threading
import traceback

import certifi

# a module import: sessionmanager imports this module through auth -> manager
import ofscraper.managers.sessionmanager.sessionmanager as sessionmanager
import ofscraper.utils.cache.cache as cache
import ofscraper.utils.config.utils.wrapper as config_wrapper
import ofscraper.utils.console as console
import ofscraper.utils.paths.common as common_paths
import ofscraper.utils.settings as settings
import ofscraper.utils.system.system as system
from ofscraper.__version__ import __dist_name__, __version__


def _check_online_notices():
    log = logging.getLogger("shared")
    try:
        print_start_message()
        print_latest_version()
    except Exception as e:
        try:
            log.debug(f"Error while printing start values: {e}")
            log.debug(traceback.format_exc())
        except (ValueError, OSError):
            pass


def printStartValues():
    print_system_log()
    print_args()
    print_config()
    # Fetch remote notice + PyPI update check in the background so startup
    # doesn't block waiting on network I/O or a sleep.
    threading.Thread(
        target=_check_online_notices,
        name="ofscraper-startup-notices",
        daemon=True,
    ).start()


def printEndValues():
    print_system_log(info_level=logging.DEBUG)
    print_start_message()


def print_system_log(info_level=logging.INFO):
    log = logging.getLogger("shared")
    # print info
    log.log(info_level, f"Log Level: {settings.get_settings().log_level}")
    log.log(info_level, f"Output Level: {settings.get_settings().output_level}")
    log.log(info_level, f"Discord Level: {settings.get_settings().discord_level}")
    log.log(info_level, f"Version: {__version__}")
    log.debug(f"Platform: {platform.platform()}")
    log.log(info_level, f"Config path: {str(common_paths.get_config_path())}")
    log.log(info_level, f"Profile path: {str(common_paths.get_profile_path())}")
    log.log(info_level, f"Log folder: {str(common_paths.get_config_home()/'logging')}")
    log.debug(f"SSL paths: {ssl.get_default_verify_paths()}")
    log.debug(f"Python version: {platform.python_version()}")
    log.debug(f"Certifi: {certifi.where()}")
    log.debug(f"CPU threads: {system.getcpu_count()}")


def print_args():
    args = settings.get_args()
    log = logging.getLogger("shared")
    log.debug(f"Args: {args}")
    log.debug(f"Command line: {sys.argv[1:]}") if len(sys.argv) > 1 else None


def print_config():
    log = logging.getLogger("shared")
    # what the run uses: config.json with the --set values over it
    log.debug(f"Config: {config_wrapper.current_config()}")


def print_start_message():
    log = logging.getLogger("shared")
    message = cache.get("OFSCRAPER_MESSAGE")
    if message:
        return message
    with sessionmanager.BareSession.get_bare_session(
        url="https://raw.githubusercontent.com/datawhores/messages/main/ofscraper.MD",
        method="get",
    ) as sess:
        data = re.sub("\n", "", sess.text)
        if not data:
            return
        cache.set("OFSCRAPER_MESSAGE", data)
        log.error(f"{data}")


def _release(version):
    match = re.match(r"\d+(?:\.\d+)*", version)
    return tuple(int(x) for x in match.group().split(".")) if match else ()


def is_newer(new_version, current_version):
    # compare release numbers only: a build's version can be ahead of PyPI's,
    # and its local part (+g<hash>) doesn't make it older
    return _release(new_version) > _release(current_version)


def pypi_url():
    # the PyPI project this copy was installed from: 'ofscraper', or
    # 'ofscraper-community' for installs published by OF-Scraper-Community
    return f"https://pypi.org/pypi/{__dist_name__}/json"


def _fetch_pypi_version() -> tuple[str, str] | None:
    log = logging.getLogger("shared")
    try:
        with sessionmanager.BareSession.get_bare_session(url=pypi_url(), method="get") as sess:
            data = sess.json()
    except Exception as e:
        log.debug(f"Couldn't check PyPI for a newer version: {e}")
        return None
    if not data:
        return None
    return data["info"]["version"], data["info"]["project_url"]


def fetch_newer_version() -> tuple[str, str] | None:
    """Return ``(new_version, project_url)`` if PyPI has a newer release, else ``None``."""
    if __version__ == "0.0.0" or ".dev" in __version__:
        return None
    latest = _fetch_pypi_version()
    if not latest:
        return None
    new_version, url = latest
    return (new_version, url) if is_newer(new_version, __version__) else None


def print_latest_version():
    log = logging.getLogger("shared")
    # runs at startup in the background, so a failed check (offline, or not on
    # PyPI yet) must not stop the run
    if __version__ == "0.0.0":
        log.warning(
            "[bold yellow]OF-Scraper can't check version (probably from zip)[/bold yellow]"
        )
        return
    latest = _fetch_pypi_version()
    if not latest:
        return
    new_version, url = latest
    if ".dev" in __version__ or not is_newer(new_version, __version__):
        log.info("OF-Scraper up to date")
    else:
        log.warning(
            f"[bold yellow]New version of OF-Scraper available[/bold yellow]: [bold]{new_version}[/bold]"
        )
        log.warning(f"[bold yellow]Project URL: {url}[/bold yellow]")


def discord_warning():
    if settings.get_settings().discord_level == "DEBUG":
        console.get_console().print(
            "[bold red]Warning Discord with DEBUG is not recommended\nAs processing messages is much slower compared to other[/bold red]"
        )
