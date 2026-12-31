import json
import logging
import re
from copy import deepcopy

import ofscraper.main.close.exit_status as exit_status
import ofscraper.prompts.prompts as prompts
import ofscraper.utils.auth.schema as auth_schema
import ofscraper.utils.auth.utils.browser_login as browser_login
import ofscraper.utils.auth.utils.dict as auth_dict
import ofscraper.utils.auth.utils.prompt as auth_prompt
import ofscraper.utils.console as console_
import ofscraper.utils.interactive as interactive
import ofscraper.utils.paths.common as common_paths
import ofscraper.utils.settings as settings
from ofscraper.prompts.cancel import cancel_scope
from ofscraper.utils.auth.utils.warning.check import check_auth_warning
from ofscraper.utils.auth.utils.warning.warning import authwarning
from ofscraper.utils.markup import escape_text


def make_auth(auth=None,include_main_menu=False):
    if settings.get_settings().auth_fail:
        logging.getLogger("shared").info("auth failed quitting on error")
        raise SystemExit(exit_status.AUTH)
    if interactive.tui_active():
        interactive.require_console("OnlyFans login")
    # once: after a login that failed, the reason is what should be above the menu
    authwarning(common_paths.get_auth_file())
    while True:
        browserSelect = prompts.prompt_for_browser_auth(include_main_menu=include_main_menu)
        if browserSelect in {"quit","main"}:
            return None,browserSelect
        with cancel_scope():
            result = _make_auth_attempt(deepcopy(auth), browserSelect)
            if result is not None:
                return result, None


def _make_auth_attempt(auth, browserSelect):
    # auth messages show even while a screen has quieted the shared console
    console = console_.get_other_console()
    auth = auth_schema.auth_schema(auth or auth_dict.get_empty())
    if browserSelect == "Paste From M-rcus' OnlyFans-Cookie-Helper":
        auth = auth_schema.auth_schema(auth_prompt.cookie_helper_extension())
    elif browserSelect == "Enter Each Field Manually":
        console.print(
            """
    You need the x-bc header, the user agent and the cookies your browser sends to onlyfans.com.
    How to find them: https://cloakedkeys.gitbook.io/ofsc/setup/getting-started/auth
    """,
            style="yellow",
        )
        auth.update(prompts.auth_prompt(auth))
        auth.pop("cookies", None)
    elif browserSelect.startswith(browser_login.CHOICE):
        auth = auth_prompt.browser_window_login(browserSelect.removeprefix(browser_login.CHOICE))
        if not auth:
            return None
    for key, item in auth.items():
        # the extra browser cookies are a dict; auth_schema cleans those
        if not isinstance(item, str):
            continue
        newitem = item.strip()
        newitem = re.sub("^ +", "", newitem)
        newitem = re.sub(" +$", "", newitem)
        newitem = re.sub("\n+", "", newitem)
        auth[key] = newitem
    authFile = common_paths.get_auth_file()
    auth = auth_schema.auth_schema(auth)
    # what a browser window gave can't have been mistyped
    if not browserSelect.startswith(browser_login.CHOICE) and not check_auth_warning(auth):
        return None
    with open(authFile, "w", encoding="utf-8") as f:
        f.write(json.dumps(auth, indent=4))
    console.print(f"Your login is saved in {escape_text(authFile)}", style="yellow")
    import ofscraper.utils.auth.file as auth_file
    import ofscraper.utils.profiles.data as profile_data

    auth_file.hide_secrets(auth)
    profile_data.clear_my_info()
    return auth
