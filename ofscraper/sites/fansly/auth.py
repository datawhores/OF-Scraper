"""Fansly credentials, kept in ``fansly_auth.json`` in the profile folder.

Fields:
- ``authorization_token``: the token the web app stores in localStorage under
  ``session_active_session`` (its ``token`` key), or the ``authorization``
  request header. Without a "Bearer" prefix.
- ``user_agent``: the user agent of the browser the token came from.
- ``check_key`` (optional): the web app's current check key, used for the
  ``fansly-client-check`` header. A built-in default is used when empty.
- ``device_id`` / ``device_id_fetched_at`` (optional): filled in automatically.
"""

import base64
import binascii
import json
import logging
import pathlib
import re
import time

import ofscraper.utils.encoding as encoding
from ofscraper.sites.fansly import constants

log = logging.getLogger("shared")

FIELDS = ("authorization_token", "user_agent", "check_key", "device_id", "device_id_fetched_at")
PLACEHOLDER = "ReplaceMe"
_cache = {"path": None, "mtime": None, "auth": None}


def empty() -> dict:
    return {
        "authorization_token": "",
        "user_agent": "",
        "check_key": "",
        "device_id": "",
        "device_id_fetched_at": 0,
    }


def auth_path() -> pathlib.Path:
    import ofscraper.utils.paths.common as common_paths

    return common_paths.get_profile_path() / constants.AUTH_FILE


def _clean(value) -> str:
    value = "" if value is None else str(value)
    return re.sub(r"\s+", "", value) if value else ""


def normalize(raw: dict) -> dict:
    auth = empty()
    raw = raw or {}
    token = _clean(raw.get("authorization_token") or raw.get("authorization") or raw.get("token"))
    if token.lower().startswith("bearer"):
        token = token[len("bearer"):]
    auth["authorization_token"] = token
    auth["user_agent"] = (raw.get("user_agent") or "").strip()
    auth["check_key"] = _clean(raw.get("check_key"))
    auth["device_id"] = _clean(raw.get("device_id"))
    try:
        auth["device_id_fetched_at"] = float(raw.get("device_id_fetched_at") or 0)
    except (TypeError, ValueError):
        auth["device_id_fetched_at"] = 0
    return auth


def _token_usable(token) -> bool:
    token = token or ""
    return len(token) >= 50 and token != PLACEHOLDER


def problems(auth: dict) -> list:
    """Reasons the auth can't be used; empty when it looks usable."""
    out = []
    ua = auth.get("user_agent") or ""
    if not _token_usable(auth.get("authorization_token")):
        out.append("authorization_token is missing or too short")
    if len(ua) < 40 or ua == PLACEHOLDER:
        out.append("user_agent is missing or too short")
    return out


def read_auth(path=None) -> dict:
    """Auth from the profile's file (missing file gives empty values)."""
    path = pathlib.Path(path or auth_path())
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return empty()
    if _cache["path"] == path and _cache["mtime"] == mtime:
        return dict(_cache["auth"])
    raw = json.loads(encoding.read_text_file(path))
    if raw is not None and not isinstance(raw, dict):
        raise ValueError(f"{path.name} doesn't hold an object of settings")
    auth = normalize(raw)
    hide_token(auth.get("authorization_token"))
    _cache.update(path=path, mtime=mtime, auth=dict(auth))
    return auth


def hide_token(token):
    """Mask the token in logs: failed requests log their headers, token included."""
    if not token or token == PLACEHOLDER:
        return
    import ofscraper.utils.logs.utils.sensitive as sensitive

    # the patterns are regexes and a token can hold "+" or "/"
    sensitive.add_sensitive_pattern(re.compile(re.escape(token)), "{fansly_token}")


def write_auth(auth: dict, path=None) -> pathlib.Path:
    path = pathlib.Path(path or auth_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(normalize(auth), indent=4), encoding="utf-8")
    _cache.update(path=None, mtime=None, auth=None)
    return path


def check_key(auth: dict) -> str:
    return auth.get("check_key") or constants.DEFAULT_CHECK_KEY


def session_id(token: str):
    """Session id carried in the token (base64 of ``<sessionId>:1:2:<hex>``)."""
    if not token:
        return None
    try:
        padded = token + "=" * (-len(token) % 4)
        decoded = base64.b64decode(padded, validate=False).decode("ascii")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    first = decoded.split(":", 1)[0]
    return first if first.isdigit() else None


def device_id_is_fresh(auth: dict, now=None) -> bool:
    now = time.time() if now is None else now
    return bool(auth.get("device_id")) and (
        now - float(auth.get("device_id_fetched_at") or 0)
    ) < constants.DEVICE_ID_MAX_AGE_SECONDS


def store_device_id(device_id: str, path=None, now=None) -> dict:
    auth = read_auth(path)
    auth["device_id"] = _clean(device_id)
    auth["device_id_fetched_at"] = time.time() if now is None else now
    write_auth(auth, path)
    return auth


BY_HAND = "Paste the token and user agent"


def _manual_auth(auth: dict, console) -> dict:
    """Prompt for the token and user agent by hand, validate, and save."""
    import ofscraper.prompts.prompts as prompts
    import ofscraper.utils.interactive as interactive

    if interactive.tui_active():
        interactive.require_console("Fansly login")
    console.print(
        "Fansly needs your authorization token and the browser's user agent.\n"
        "Token: in the browser's devtools on fansly.com, Application (Firefox: Storage) > Local Storage >\n"
        "session_active_session > token, or the 'authorization' header of an API request.\n"
        f"They are saved to {auth_path()}",
        style="yellow",
    )
    while True:
        auth["authorization_token"] = _clean(token_prompt(auth.get("authorization_token")))
        auth["user_agent"] = prompts.user_agent_prompt(auth.get("user_agent")).strip()
        issues = problems(auth)
        if not issues:
            break
        console.print("; ".join(issues), style="red")
    write_auth(auth)
    hide_token(auth.get("authorization_token"))
    return auth


def make_auth(auth=None, browser=False) -> dict:
    """Get the token and user agent, then save them. With ``browser``, a
    browser window is offered first, where one is installed."""
    import ofscraper.prompts.promptConvert as promptClasses
    import ofscraper.utils.auth.utils.browser_login as browser_login
    import ofscraper.utils.auth.utils.prompt as auth_prompt
    import ofscraper.utils.console as console_
    import ofscraper.utils.settings as settings
    from ofscraper.prompts.cancel import PromptCancelled, _can_cancel, cancel_scope

    if settings.get_settings().auth_fail:
        import ofscraper.main.close.exit_status as exit_status

        log.info("auth failed quitting on error")
        raise SystemExit(exit_status.AUTH)
    auth = normalize(auth or read_auth())
    console = console_.get_other_console()
    windows = (
        [f"{browser_login.CHOICE}{name}" for name in browser_login.installed()]
        if browser
        else []
    )
    while windows:
        question = {
            "type": "list",
            "name": "login",
            "message": "How do you want to log in to Fansly?",
            "choices": [*windows, BY_HAND],
        }
        chosen = promptClasses.batchConverter(question)["login"]
        if not chosen:
            if _can_cancel.get():
                raise PromptCancelled()
            return _manual_auth(dict(auth), console)
        if chosen == BY_HAND:
            saved = None
            with cancel_scope():
                saved = _manual_auth(dict(auth), console)
            if saved is not None:
                return saved
            continue
        login = auth_prompt.browser_window_login(
            chosen.removeprefix(browser_login.CHOICE), browser_login.FANSLY
        )
        if login:
            auth.update(login)
            path = write_auth(auth)
            hide_token(auth.get("authorization_token"))
            console.print(f"Your Fansly login is saved in {path}", style="yellow")
            return auth
    return _manual_auth(auth, console)


def edit_auth(browser=False) -> dict:
    """Edit ``fansly_auth.json`` from the interactive menu; ``browser`` offers
    a browser window first."""
    import ofscraper.utils.console as console_

    try:
        current = read_auth()
    except (ValueError, OSError):
        current = empty()
    updated = make_auth(current, browser=browser)
    # make_auth returns only after saving; cancelled or failed edits keep the cache.
    import ofscraper.utils.profiles.data as profile_data

    profile_data.clear_my_info()
    console_.get_other_console().print("Your `fansly_auth.json` file has been edited.")
    return updated


def token_prompt(current):
    from InquirerPy.validator import EmptyInputValidator

    import ofscraper.prompts.promptConvert as promptClasses

    name = "input"
    # a blank answer keeps the current token only when there is one worth
    # keeping: the placeholder or a token too short to work has to be replaced
    keep = _token_usable(current)
    question = {
        "type": "input",
        "name": name,
        "message": (
            "Enter the Fansly authorization token (leave blank to keep current)"
            if keep
            else "Enter the Fansly authorization token"
        ),
        "default": "",
        "secret": True,
    }
    if not keep:
        question["validate"] = EmptyInputValidator()
    answers = promptClasses.batchConverter(question)
    # a skipped prompt (Ctrl+Z) answers None
    value = answers[name] or ""
    return value if value.strip() else (current or "")


def load() -> dict:
    """Auth for this run; prompts when it is missing or unusable."""
    try:
        auth = read_auth()
    except (ValueError, OSError) as e:  # not JSON (JSONDecodeError), or not an object
        import ofscraper.main.close.exit_status as exit_status

        log.error(
            f"{auth_path().name} can't be read ({e}). Fix the file, or delete it"
            " to enter the auth again."
        )
        raise SystemExit(exit_status.AUTH)
    if problems(auth):
        log.info("Fansly auth is missing or incomplete")
        auth = make_auth(auth, browser=True)
    return auth
