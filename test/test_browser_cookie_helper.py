"""browser_cookie_helper reads the browser's cookies without the requests package."""

import builtins
import http.cookiejar
import importlib
import sys
from types import SimpleNamespace

import pytest

import ofscraper.utils.auth.utils.prompt as auth_prompt


def _cookie(name, value, *, domain=".onlyfans.com", expires=None):
    return http.cookiejar.Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain=domain,
        domain_specified=True,
        domain_initial_dot=domain.startswith("."),
        path="/",
        path_specified=True,
        secure=True,
        expires=expires,
        discard=expires is None,
        comment=None,
        comment_url=None,
        rest={},
    )


def test_browser_cookie_helper_without_requests(monkeypatch):
    # Make `import requests` fail, then reload the module so it is imported
    # the way it would be in an environment without requests.
    real_import = builtins.__import__

    def no_requests(name, *args, **kwargs):
        if name == "requests" or name.startswith("requests."):
            raise ImportError("requests is not installed")
        return real_import(name, *args, **kwargs)

    for name in [m for m in sys.modules if m == "requests" or m.startswith("requests.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(builtins, "__import__", no_requests)
    module = importlib.reload(auth_prompt)
    monkeypatch.setattr(builtins, "__import__", real_import)

    seen = {}

    def fake_browser(domain_name):
        seen["domain_name"] = domain_name
        jar = http.cookiejar.CookieJar()
        jar.set_cookie(_cookie("sess", "sess-value"))
        jar.set_cookie(_cookie("auth_id", "424242"))
        jar.set_cookie(_cookie("other", "ignored"))
        return jar

    monkeypatch.setattr(module.browser_cookie3, "chrome", fake_browser, raising=False)
    monkeypatch.setattr(module.prompts, "xbc_prompt", lambda current: "xbc-value")
    monkeypatch.setattr(module.prompts, "user_agent_prompt", lambda current: "ua")
    monkeypatch.setattr(module.console, "get_other_console", lambda: SimpleNamespace(print=lambda *a, **k: None))

    auth = {"sess": "", "auth_id": "", "auth_uid": "", "x-bc": "", "user_agent": ""}
    module.browser_cookie_helper(auth, "Chrome")

    assert seen["domain_name"] == "onlyfans.com"
    assert auth["sess"] == "sess-value"
    assert auth["auth_id"] == "424242"
    # A cookie the browser doesn't have stays empty.
    assert auth["auth_uid"] == ""
    assert auth["x-bc"] == "xbc-value"
    assert auth["user_agent"] == "ua"
    assert auth["cookies"] == {"other": "ignored"}


def test_browser_cookie_helper_overwrites_stale_cookies_and_picks_non_empty_uid(monkeypatch):
    jar = http.cookiejar.CookieJar()
    jar.set_cookie(_cookie("sess", "from-browser"))
    jar.set_cookie(_cookie("auth_id", "222"))
    jar.set_cookie(_cookie("auth_uid_", ""))
    jar.set_cookie(_cookie("auth_uid_222", "new-uid"))
    monkeypatch.setattr(
        auth_prompt.browser_cookie3, "firefox", lambda domain_name: jar, raising=False
    )
    monkeypatch.setattr(auth_prompt.prompts, "xbc_prompt", lambda current: current)
    monkeypatch.setattr(auth_prompt.prompts, "user_agent_prompt", lambda current: current)
    monkeypatch.setattr(auth_prompt.console, "get_other_console", lambda: SimpleNamespace(print=lambda *a, **k: None))

    auth = {"sess": "stale-sess", "auth_id": "111", "auth_uid": "stale-uid", "x-bc": "x", "user_agent": "u"}
    result = auth_prompt.browser_cookie_helper(auth, "Firefox")

    assert result["sess"] == "from-browser"
    assert result["auth_id"] == "222"
    assert result["auth_uid"] == "new-uid"


def test_browser_cookie_helper_uses_only_this_accounts_uid(monkeypatch):
    # the old auth.json value and another account's auth_uid_<id> cookie
    # both belong to someone else: without auth_uid_<auth_id>, it's empty
    jar = http.cookiejar.CookieJar()
    jar.set_cookie(_cookie("sess", "from-browser"))
    jar.set_cookie(_cookie("auth_id", "222"))
    jar.set_cookie(_cookie("auth_uid_333", "other-account-uid"))
    monkeypatch.setattr(
        auth_prompt.browser_cookie3, "firefox", lambda domain_name: jar, raising=False
    )
    monkeypatch.setattr(auth_prompt.prompts, "xbc_prompt", lambda current: current)
    monkeypatch.setattr(auth_prompt.prompts, "user_agent_prompt", lambda current: current)
    monkeypatch.setattr(auth_prompt.console, "get_other_console", lambda: SimpleNamespace(print=lambda *a, **k: None))

    auth = {"sess": "stale-sess", "auth_id": "111", "auth_uid": "stale-uid", "x-bc": "x", "user_agent": "u"}
    result = auth_prompt.browser_cookie_helper(auth, "Firefox")

    assert result["auth_id"] == "222"
    assert result["auth_uid"] == ""


def test_browser_cookie_helper_returns_none_when_no_cookies_found(monkeypatch, tmp_path):
    import ofscraper.utils.auth.make as auth_make

    auth_path = tmp_path / "auth.json"
    printed = []
    monkeypatch.setattr(auth_make.common_paths, "get_auth_file", lambda: auth_path)
    monkeypatch.setattr(auth_prompt.browser_cookie3, "firefox", lambda domain_name="": [], raising=False)
    monkeypatch.setattr(
        auth_prompt.console,
        "get_other_console",
        lambda: SimpleNamespace(print=lambda *a, **k: printed.append(" ".join(map(str, a)))),
    )
    monkeypatch.setattr(
        auth_prompt.prompts,
        "xbc_prompt",
        lambda current: pytest.fail("should not prompt for x-bc when cookies were not extracted"),
    )

    result = auth_make._make_auth_attempt({}, "Firefox")
    assert result is None
    assert not auth_path.exists()
    assert any("Firefox" in line for line in printed)


def test_browser_cookie_helper_handles_extraction_error(monkeypatch, tmp_path):
    import ofscraper.utils.auth.make as auth_make

    auth_path = tmp_path / "auth.json"
    printed = []

    def fail(domain_name=""):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(auth_make.common_paths, "get_auth_file", lambda: auth_path)
    monkeypatch.setattr(auth_prompt.browser_cookie3, "firefox", fail, raising=False)
    monkeypatch.setattr(
        auth_prompt.console,
        "get_other_console",
        lambda: SimpleNamespace(print=lambda *a, **k: printed.append(" ".join(map(str, a)))),
    )

    result = auth_make._make_auth_attempt({}, "Firefox")
    assert result is None
    assert not auth_path.exists()
    assert any("Firefox" in line for line in printed)


def test_a_login_with_extra_browser_cookies_is_saved(monkeypatch, tmp_path):
    # the extra cookies are a dict; the save step cleaned every value as text
    # ('dict' object has no attribute 'strip') and nothing was saved
    import json

    import ofscraper.utils.auth.make as auth_make
    import ofscraper.utils.auth.utils.browser_login as browser_login
    import ofscraper.utils.logs.utils.sensitive as sensitive
    import ofscraper.utils.profiles.data as profile_data

    auth_path = tmp_path / "auth.json"
    monkeypatch.setattr(auth_make.common_paths, "get_auth_file", lambda: auth_path)
    monkeypatch.setattr(sensitive, "add_sensitive_pattern", lambda pat, repl: None)
    monkeypatch.setattr(profile_data, "clear_my_info", lambda: None)
    monkeypatch.setattr(auth_prompt.console, "get_other_console", lambda: SimpleNamespace(print=lambda *a, **k: None))
    monkeypatch.setattr(
        auth_prompt,
        "browser_window_login",
        lambda name: {
            "sess": " sess-value\n",
            "auth_id": "424242",
            "auth_uid": "",
            "user_agent": "ua",
            "x-bc": "xbc",
            "cookies": {"fp": "fp-value", "lang": "en"},
        },
    )

    result = auth_make._make_auth_attempt({}, f"{browser_login.CHOICE}Edge")

    saved = json.loads(auth_path.read_text(encoding="utf-8"))
    assert saved == result
    assert saved["sess"] == "sess-value"
    assert saved["cookies"] == {"fp": "fp-value", "lang": "en"}


def test_browser_choice_fills_the_saved_auth_layout(monkeypatch):
    """
    The menu passes the auth in the layout auth.json uses, whose key is
    auth_uid. The helper read auth_uid_ from it (KeyError) and returned
    nothing for the caller to save.
    """
    import ofscraper.utils.auth.schema as auth_schema
    import ofscraper.utils.auth.utils.dict as auth_dict

    jar = http.cookiejar.CookieJar()
    jar.set_cookie(_cookie("sess", "sess-value"))
    jar.set_cookie(_cookie("auth_id", "424242"))
    jar.set_cookie(_cookie("auth_uid_424242", "2fa-value"))
    monkeypatch.setattr(
        auth_prompt.browser_cookie3, "chrome", lambda domain_name: jar, raising=False
    )
    monkeypatch.setattr(auth_prompt.prompts, "xbc_prompt", lambda current: "xbc")
    monkeypatch.setattr(auth_prompt.prompts, "user_agent_prompt", lambda current: "ua")
    monkeypatch.setattr(auth_prompt.console, "get_other_console", lambda: SimpleNamespace(print=lambda *a, **k: None))

    auth = auth_schema.auth_schema(auth_dict.get_empty())
    result = auth_prompt.browser_cookie_helper(auth, "Chrome")

    assert result == {
        "sess": "sess-value",
        "auth_id": "424242",
        "auth_uid": "2fa-value",
        "user_agent": "ua",
        "x-bc": "xbc",
    }


def test_extra_browser_cookies_flow_from_login_through_schema_requests_and_redaction(
    monkeypatch, patch_settings
):
    import ofscraper.utils.auth.file as auth_file
    import ofscraper.utils.auth.request as auth_request
    import ofscraper.utils.auth.schema as auth_schema
    import ofscraper.utils.auth.utils.browser_login as browser_login
    import ofscraper.utils.logs.utils.sensitive as sensitive

    patch_settings(anon=False)

    # browser_login._auth preserves extra cookies while dropping other accounts' auth_uid_*
    login = browser_login._auth(
        {
            "sess": "sess-secret-token-1234",
            "auth_id": "424242",
            "auth_uid_424242": "2fa-val",
            "auth_uid_999999": "other-user-uid",
            "fp": "fp-secret-value-5678",
            "csrf": "csrf-secret-value",
            "lang": "en",
        },
        "xbc-secret-token-1234",
        "Mozilla/5.0",
    )
    assert login["cookies"] == {
        "fp": "fp-secret-value-5678",
        "csrf": "csrf-secret-value",
        "lang": "en",
    }

    # auth_schema preserves extra cookies and strips any colliding core keys
    cleaned = auth_schema.auth_schema(
        {
            **login,
            "cookies": {
                **login["cookies"],
                "sess": "must-not-override",
                "auth_uid_": "must-not-override",
            },
        }
    )
    assert cleaned["cookies"] == login["cookies"]

    # add_cookies sends extra cookies with core auth keys taking precedence
    monkeypatch.setattr(auth_request.auth_file, "read_auth", lambda: cleaned)
    sent = auth_request.add_cookies()
    assert sent == {
        "fp": "fp-secret-value-5678",
        "csrf": "csrf-secret-value",
        "lang": "en",
        "sess": "sess-secret-token-1234",
        "auth_id": "424242",
        "auth_uid_": "2fa-val",
    }

    # hide_secrets masks sensitive extra cookies without masking short values like "en"
    patterns = []
    monkeypatch.setattr(
        sensitive,
        "add_sensitive_pattern",
        lambda pat, repl: patterns.append((pat, repl)),
    )
    auth_file.hide_secrets(cleaned)
    replacements = {repl for _, repl in patterns}
    assert {"{sess}", "{x-bc}", "{fp}", "{csrf}"} <= replacements
    assert "{lang}" not in replacements


def test_invalid_extra_cookies_are_filtered_for_aiohttp_and_httpx(monkeypatch, patch_settings):
    import http.cookies

    import httpx

    import ofscraper.utils.auth.request as auth_request
    import ofscraper.utils.auth.schema as auth_schema

    patch_settings(anon=False)

    raw_auth = {
        "sess": "sess-value",
        "auth_id": "424242",
        "auth_uid": "2fa-val",
        "user_agent": "Mozilla/5.0",
        "x-bc": "xbc-value",
        "cookies": {
            "fp": "fp-valid_123=",
            "quoted": '"ok"',
            "path": "reserved-name",
            "Domain": "reserved-name-case",
            "bad name": "has-space-in-name",
            "bad=name": "has-equals-in-name",
            "bad;name": "has-semicolon-in-name",
            "non\u00e9ascii": "non-ascii-name",
            "unicode_val": "caf\u00e9",
            "snowman": "val\u2603",
            "ctrl_cr": "a\rb",
            "ctrl_lf": "a\nb",
            "ctrl_nul": "a\x00b",
            "semi_val": "a;b",
            "space_val": "a b",
            "non_str": 12345,
        },
    }

    cleaned = auth_schema.auth_schema(raw_auth)
    assert cleaned["cookies"] == {"fp": "fp-valid_123=", "quoted": '"ok"'}

    # add_cookies also filters defensively even if read_auth returns uncleaned extra cookies
    monkeypatch.setattr(auth_request.auth_file, "read_auth", lambda: raw_auth)
    sent = auth_request.add_cookies()
    assert sent == {
        "fp": "fp-valid_123=",
        "quoted": '"ok"',
        "sess": "sess-value",
        "auth_id": "424242",
        "auth_uid_": "2fa-val",
    }

    # aiohttp's SimpleCookie accepts every emitted cookie without CookieError
    sc = http.cookies.SimpleCookie()
    for name, value in sent.items():
        sc[name] = value
    assert sc.output(header="", sep=";").strip()

    # httpx encodes the Cookie header as strict ASCII without UnicodeEncodeError
    req = httpx.Request("GET", "https://onlyfans.com", cookies=sent)
    cookie_header = req.headers["cookie"]
    cookie_header.encode("ascii")


def test_browser_cookie_helper_filters_domains_and_expired_cookies(monkeypatch):
    import time

    now = int(time.time())
    jar = http.cookiejar.CookieJar()
    jar.set_cookie(_cookie("sess", "sess-value", domain=".onlyfans.com", expires=now + 3600))
    jar.set_cookie(_cookie("auth_id", "424242", domain="onlyfans.com", expires=None))
    jar.set_cookie(_cookie("fp", "active-fp", domain=".onlyfans.com", expires=now + 3600))
    jar.set_cookie(_cookie("lang", "en", domain="ONLYFANS.COM", expires=None))
    # Expired OnlyFans cookie must be excluded
    jar.set_cookie(_cookie("expired_cookie", "old", domain=".onlyfans.com", expires=now - 60))
    # 3rd-party lookalikes and unrelated subdomains must be excluded
    jar.set_cookie(_cookie("lookalike", "bad1", domain="notonlyfans.com", expires=now + 3600))
    jar.set_cookie(_cookie("evil_suffix", "bad2", domain="onlyfans.com.evil.com", expires=now + 3600))
    jar.set_cookie(_cookie("sub_cookie", "bad3", domain="sub.onlyfans.com", expires=now + 3600))

    monkeypatch.setattr(
        auth_prompt.browser_cookie3, "chrome", lambda domain_name: jar, raising=False
    )
    monkeypatch.setattr(auth_prompt.prompts, "xbc_prompt", lambda current: "xbc")
    monkeypatch.setattr(auth_prompt.prompts, "user_agent_prompt", lambda current: "ua")
    monkeypatch.setattr(
        auth_prompt.console,
        "get_other_console",
        lambda: SimpleNamespace(print=lambda *a, **k: None),
    )

    auth = {"sess": "", "auth_id": "", "auth_uid": "", "x-bc": "", "user_agent": ""}
    result = auth_prompt.browser_cookie_helper(auth, "Chrome")

    assert result["sess"] == "sess-value"
    assert result["auth_id"] == "424242"
    assert result["cookies"] == {"fp": "active-fp", "lang": "en"}


def test_manual_auth_entry_clears_stale_extra_cookies(monkeypatch, tmp_path):
    import json

    import ofscraper.utils.auth.make as auth_make
    import ofscraper.utils.logs.utils.sensitive as sensitive
    import ofscraper.utils.profiles.data as profile_data

    auth_path = tmp_path / "auth.json"
    monkeypatch.setattr(auth_make.common_paths, "get_auth_file", lambda: auth_path)
    monkeypatch.setattr(auth_make, "check_auth_warning", lambda auth: True)
    monkeypatch.setattr(sensitive, "add_sensitive_pattern", lambda pat, repl: None)
    monkeypatch.setattr(profile_data, "clear_my_info", lambda: None)
    monkeypatch.setattr(
        auth_make.console_,
        "get_other_console",
        lambda: SimpleNamespace(print=lambda *a, **k: None),
    )
    monkeypatch.setattr(
        auth_make.prompts,
        "auth_prompt",
        lambda current: {
            "sess": "new-sess",
            "auth_id": "999999",
            "auth_uid": "",
            "x-bc": "new-xbc",
            "user_agent": "new-ua",
        },
    )

    old_auth = {
        "sess": "old-sess",
        "auth_id": "111111",
        "auth_uid": "old-uid",
        "x-bc": "old-xbc",
        "user_agent": "old-ua",
        "cookies": {"fp": "stale-fp", "csrf": "stale-csrf"},
    }
    result = auth_make._make_auth_attempt(old_auth, "Enter Each Field Manually")

    saved = json.loads(auth_path.read_text(encoding="utf-8"))
    assert "cookies" not in result
    assert "cookies" not in saved
    assert saved["sess"] == "new-sess"
    assert saved["auth_id"] == "999999"
