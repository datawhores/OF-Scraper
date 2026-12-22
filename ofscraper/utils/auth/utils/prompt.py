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

import ofscraper.prompts.prompts as prompts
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
        jar = loader(domain_name="onlyfans")
        temp = {cookie.name: cookie.value for cookie in jar}
    except Exception as e:
        log.debug(f"Browser cookie extraction failed for {browserSelect}: {type(e).__name__}")
        console.get_other_console().print(
            f"Could not extract OnlyFans cookies from {safe_browser} ({escape_text(e)}). "
            "Make sure you are logged in using the default profile, try closing "
            f"{safe_browser} first, or choose another auth method.",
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
    console.get_other_console().print(
        "You'll need to go to onlyfans.com and retrive/update header information\nGo to https://github.com/datawhores/OF-Scraper and find the section named 'Getting Your Auth Info'\nCookie information has been retived automatically\nSo You only need to retrive the x-bc header and the user-agent",
        style="yellow",
    )
    auth["x-bc"] = prompts.xbc_prompt(auth.get("x-bc"))
    auth["user_agent"] = prompts.user_agent_prompt(auth.get("user_agent"))
    return auth


def browser_window_login(name):
    """Log in through a window of the installed browser ``name``; None when
    it didn't work."""
    path = browser_login.installed().get(name)
    out = console.get_other_console()
    out.print(
        f"Log in to OnlyFans in the {name} window that opens. "
        + (
            "Once you see your feed, close the window (on a Mac, quit the browser)."
            if name in browser_login.FIREFOX
            else "It closes by itself once you're logged in."
        ),
        style="yellow",
    )
    try:
        return browser_login.log_in(name, path)
    except (browser_login.LoginError, OSError) as e:
        out.print(
            f"No login was read from {name}: {escape_text(e)}. Try again, or choose another auth method.",
            style="yellow",
        )
        return None


def cookie_helper_extension():
    result=prompts.auth_full_paste()
    return result.get("auth") or result
