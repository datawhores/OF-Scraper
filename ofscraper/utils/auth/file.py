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

import json
import logging
import re

import ofscraper.sites as sites
import ofscraper.utils.auth.make as make
import ofscraper.utils.auth.schema as auth_schema
import ofscraper.utils.auth.utils.dict as auth_dict
import ofscraper.utils.auth.utils.error as auth_error
import ofscraper.utils.console as console
import ofscraper.utils.logs.utils.sensitive as sensitive
import ofscraper.utils.paths.common as common_paths


def read_auth():
    """
    Reads and validates the auth file, handling errors interactively.
    Returns the auth dictionary
    """
    while True:
        try:
            # Attempt to get the auth data
            old_auth = auth_dict.get_auth_dict()
            auth = auth_schema.auth_schema(old_auth)

            # Perform normal logic checks
            if auth_schema.auth_key_missing(old_auth):
                auth = write_auth(auth)
            if auth_schema.auth_key_null(auth):
                auth,_ = make.make_auth(auth)

            # If all checks pass, break the loop and return the auth data
            break

        except (FileNotFoundError, json.JSONDecodeError) as e:
            result = auth_error.handle_auth_errors(e)
            if result =="quit":
                import ofscraper.main.close.exit_status as exit_status

                logging.getLogger("shared").info("unable to read auth file")
                raise SystemExit(exit_status.AUTH) from e
    hide_secrets(auth)
    return auth


MIN_SECRET_LENGTH = 8


def hide_secrets(auth):
    """Mask the session cookie and the x-bc value wherever they appear in a
    log line.

    Request headers are logged when a request fails: the cookie header holds
    ``sess=<value>`` and the ``x-bc`` header holds the auth.json value.
    Registering the values themselves covers every form they are logged in
    (cookie header, dict repr, JSON).
    """
    if not isinstance(auth, dict):
        return
    for key, replacement in (("sess", "{sess}"), ("x-bc", "{x-bc}")):
        value = auth.get(key)
        # a real value is long; a stray short one (e.g. a placeholder)
        # would mask ordinary words in every log line
        if value and len(str(value)) >= MIN_SECRET_LENGTH:
            sensitive.add_sensitive_pattern(
                re.compile(re.escape(str(value))), replacement
            )
    extra = auth.get("cookies")
    if isinstance(extra, dict):
        sensitive_names = {"auth_hash", "csrf", "fp", "st"}
        for name, value in extra.items():
            text = str(value) if value is not None else ""
            min_len = MIN_SECRET_LENGTH if name in sensitive_names else 16
            if len(text) >= min_len:
                sensitive.add_sensitive_pattern(
                    re.compile(re.escape(text)), f"{{{name}}}"
                )


def edit_auth():
    """
    Opens the auth editing menu, handling errors interactively.
    Returns the new auth dictionary or a command string ('quit', 'main').
    """
    if sites.is_fansly():
        import ofscraper.sites.fansly.auth as fansly_auth

        return fansly_auth.edit_auth()

    while True:
        try:
            auth_dict.get_auth_dict()
            break
        except (FileNotFoundError, json.JSONDecodeError) as e:
            # Delegate error handling
            result = auth_error.handle_auth_errors(e,include_main_menu=True)
            if result in {"quit", "main"}:
                return result

    current_auth = auth_dict.get_auth_dict()
    new_auth,result = make.make_auth(current_auth, include_main_menu=True)

    # Check if the user quit from the edit menu itself
    if result in {"quit", "main"}:
        return result

    import ofscraper.utils.profiles.data as profile_data

    hide_secrets(new_auth)
    profile_data.clear_my_info()
    console.get_other_console().print("Your `auth.json` file has been edited.")
    return new_auth


def write_auth(auth):
    if isinstance(auth, dict):
        auth = json.dumps(auth, indent=4)
    with open(common_paths.get_auth_file(), "w", encoding="utf-8") as f:
        f.write(auth)
    return auth_dict.get_auth_dict(auth)
