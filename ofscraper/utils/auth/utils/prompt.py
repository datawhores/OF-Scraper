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
import sqlite3

import ofscraper.prompts.prompts as prompts
import ofscraper.utils.auth.utils.browser_login as browser_login
import ofscraper.utils.console as console
from ofscraper.utils.markup import escape_text
from ofscraper.vendor import browser_cookie3

log = logging.getLogger("shared")


def browser_window_login(name, site=None):
    """Log in to ``site`` (OnlyFans by default) through a window of the
    installed browser ``name``; None when it didn't work."""
    site = site or browser_login.ONLYFANS
    path = browser_login.installed().get(name)
    out = console.get_other_console()
    safari_note = (
        "  (If an age or ID check asks to upload a file or use your camera, use Chrome or Firefox instead.)\n"
        if name == "Safari"
        else ""
    )
    out.print(
        f"\n[bold]Log in with {name}[/bold]\n"
        f"  1. Log in to {site.name} in the window that opens.\n"
        "  2. Finish any age or ID check it asks for.\n"
        "  3. Once you see your feed, close the window. Then wait here: it can take up to 10 seconds.\n"
        "  To stop without logging in, close the window.\n"
        f"{safari_note}",
        style="yellow",
    )
    try:
        return browser_login.log_in(name, path, site)
    except (browser_login.LoginError, browser_cookie3.BrowserCookieError, sqlite3.Error, OSError, ValueError, KeyError) as e:
        if not isinstance(e, (browser_login.LoginError, OSError)):
            log.debug("browser login", exc_info=True)
            e = f"The login couldn't be read from {name}."
        out.print(
            f"\n[bold red]You're not logged in yet[/bold red]\n{escape_text(e)}\n"
            "To try again, choose how to log in below.",
            style="yellow",
        )
        return None


def cookie_helper_extension():
    result=prompts.auth_full_paste()
    return result.get("auth") or result
