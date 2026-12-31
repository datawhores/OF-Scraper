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
import ofscraper.utils.auth.data as auth_data
import ofscraper.utils.auth.utils.browser_login as browser_login
import ofscraper.utils.console as console
from ofscraper.utils.markup import escape_text
from ofscraper.vendor import browser_cookie3

log = logging.getLogger("shared")


def browser_cookie_helper(auth, browserSelect):
    loader_name = browserSelect.lower().replace(" ", "_")
    loader = getattr(browser_cookie3, loader_name, None)
    safe_browser = escape_text(browserSelect)
    if loader is None:
        console.get_other_console().print(
            f"Browser extraction is not available for {safe_browser}. "
            "Try another browser or enter the fields manually.",
            style="yellow",
        )
        return None
    try:
        jar = loader(domain_name="onlyfans.com")
        temp = auth_data.cookies_from_jar(jar)
    except Exception as e:
        log.debug(f"Browser cookie extraction failed for {browserSelect}: {type(e).__name__}")
        hint = (
            "On macOS, reading Safari's cookies requires granting Full Disk Access to your "
            "terminal, or choose 'Log In With Safari' instead."
            if loader_name == "safari"
            else (
                "Make sure you are logged in using the default profile, try closing "
                f"{safe_browser} first, or choose another auth method."
            )
        )
        console.get_other_console().print(
            f"Could not extract OnlyFans cookies from {safe_browser} ({escape_text(e)}). {hint}",
            style="yellow",
        )
        return None

    missing = [key for key in ("sess", "auth_id") if not temp.get(key)]
    if missing:
        console.get_other_console().print(
            f"Could not find OnlyFans cookies ({', '.join(missing)}) in {safe_browser}. "
            "Make sure you are logged in using the default profile, try closing "
            f"{safe_browser} first, or choose another auth method.",
            style="yellow",
        )
        return None

    for key in ["sess", "auth_id"]:
        auth[key] = temp[key]
    # the browser's 2FA cookie is named auth_uid_<user id>; another id's
    # cookie, or the old auth.json value, belongs to a different login
    auth["auth_uid"] = temp.get(f"auth_uid_{auth['auth_id']}", "")
    extra = auth_data.extra_cookies(temp)
    if extra:
        auth["cookies"] = extra
    else:
        auth.pop("cookies", None)
    console.get_other_console().print(
        "The cookies were read from the browser. You still need its x-bc header and user agent.\nHow to find them: https://cloakedkeys.gitbook.io/ofsc/setup/getting-started/auth",
        style="yellow",
    )
    auth["x-bc"] = prompts.xbc_prompt(auth.get("x-bc"))
    auth["user_agent"] = prompts.user_agent_prompt(auth.get("user_agent"))
    return auth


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
