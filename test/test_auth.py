"""Auth check rules, auth prompt choices, sign status, and auth data parsing."""

import hashlib
import logging
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest

import ofscraper.data.api.init as init
import ofscraper.data.api.me as me
import ofscraper.managers.sessionmanager.ofsession as ofsession
import ofscraper.utils.auth.data as auth_data
import ofscraper.utils.auth.file as auth_file
import ofscraper.utils.auth.make as auth_make
import ofscraper.utils.auth.request as auth_requests
import ofscraper.utils.auth.schema as auth_schema
import ofscraper.utils.checkers as checkers
import ofscraper.utils.menu as menu
import ofscraper.utils.profiles.data as profile_data

# ----------------------------------------------------------------------
# Dynamic rule validation and signing
# ----------------------------------------------------------------------


class AuthPrompted(Exception):
    pass


@pytest.fixture
def rule_host_replies(monkeypatch, patch_settings):
    """The dynamic-rule host answers with the given JSON."""
    patch_settings(anon=False, dynamic_rules="xagler", profile="main_profile")
    monkeypatch.setattr(init.log, "traceback_", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(checkers.auth_file, "read_auth", lambda: {})
    # no rule cached from an earlier check, and nothing written to the cache
    monkeypatch.setattr(auth_requests, "curr_auth", None)
    monkeypatch.setattr(auth_requests, "last_check", None)
    monkeypatch.setattr(auth_requests, "rejected_rules", [])
    monkeypatch.setattr(auth_requests.cache, "set", lambda *a, **k: None)

    def make_auth(*args, **kwargs):
        raise AuthPrompted

    monkeypatch.setattr(checkers.make, "make_auth", make_auth)
    signed_headers = []

    # /me signs its request with the fetched rule and answers isAuth true
    def scrape_user():
        headers = auth_requests.create_sign(
            "https://onlyfans.com/api2/v2/users/me", {"user-id": "42"}
        )
        signed_headers.append(dict(headers))
        return {"isAuth": True}

    monkeypatch.setattr(init.me, "scrape_user", scrape_user)

    def set_reply(content):
        @contextmanager
        def requests(url, *args, **kwargs):
            yield SimpleNamespace(json_=lambda: content)

        @contextmanager
        def get_session(*args, **kwargs):
            yield SimpleNamespace(requests=requests)

        monkeypatch.setattr(
            auth_requests.manager,
            "Manager",
            SimpleNamespace(session=SimpleNamespace(get_session=get_session)),
        )
        return signed_headers

    return set_reply


@pytest.mark.parametrize(
    "content,detail",
    [
        ({}, "missing static_param, format, checksum_indexes, checksum_constant"),
        (None, "expected a JSON object, got null"),
        ([], "expected a JSON object, got list"),
        ({"static_param": "a", "suffix": "s", "checksum_indexes": [1]}, "missing prefix"),
    ],
    ids=["empty-object", "null", "list", "missing-keys"],
)
def test_broken_rule_is_reported_as_unusable(rule_host_replies, caplog, content, detail):
    signed_headers = rule_host_replies(content)
    with caplog.at_level(logging.INFO, logger="shared"):
        with pytest.raises(checkers.AuthCheckUnavailable):
            checkers.check_auth()

    # every source sends the same reply here, so the fallbacks fail too
    assert f"xagler: unusable rule: {detail}" in caplog.text
    assert "This isn't a problem with your auth" in caplog.text
    assert "Auth Failed" not in caplog.text
    assert signed_headers == []


def test_usable_rule_still_signs(rule_host_replies):
    rule = {
        "static_param": "a",
        "format": "1:{}:{:x}:2",
        "checksum_indexes": [1, 2],
        "checksum_constant": 3,
    }
    signed_headers = rule_host_replies(rule)
    assert checkers.check_auth() is None
    assert len(signed_headers) == 1

    signed = auth_requests.create_sign(
        "https://onlyfans.com/api2/v2/users/me", {"user-id": "42"}
    )
    for headers in (signed_headers[0], signed):
        assert headers["time"].isdigit()
        expected_sha = hashlib.sha1(
            f"a\n{headers['time']}\n/api2/v2/users/me\n42".encode("utf-8"),
            usedforsecurity=False,
        ).hexdigest()
        sha_bytes = expected_sha.encode("ascii")
        expected_checksum = sum(sha_bytes[i] for i in rule["checksum_indexes"]) + rule["checksum_constant"]
        assert headers["sign"] == f"1:{expected_sha}:{abs(expected_checksum):x}:2"


# ----------------------------------------------------------------------
# Dynamic rule fetch failure and /me retry boundary
# ----------------------------------------------------------------------

ME_RETRIES = 3


@pytest.fixture
def rule_host_down(monkeypatch, patch_settings):
    """Every dynamic-rule source times out; no rule is cached."""
    patch_settings(anon=False, dynamic_rules="xagler", ssl_verify="false")
    monkeypatch.setattr(init.log, "traceback_", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(auth_requests, "curr_auth", None)
    monkeypatch.setattr(auth_requests, "last_check", None)
    monkeypatch.setattr(auth_requests, "rejected_rules", [])
    fetches = []

    def fetch_rule():
        fetches.append(1)
        raise httpx.ConnectTimeout(
            "timed out",
            request=httpx.Request("GET", "https://raw.githubusercontent.com/rule"),
        )

    # the fallback sources are down too
    for source in ["xagler", *auth_requests.FALLBACK_SOURCES]:
        monkeypatch.setattr(auth_requests, f"get_request_auth_{source}", fetch_rule)

    return fetches


def test_failed_rule_fetch_is_not_repeated_by_me_retries(rule_host_down, monkeypatch):
    expected_fetches = len({"xagler", *auth_requests.FALLBACK_SOURCES})
    me_calls = []
    monkeypatch.setattr(init.me, "scrape_user", lambda: me_calls.append(1))

    status, message = init.auth_status()
    assert status == "UNAVAILABLE"
    assert message is not None
    assert "timed out" in message
    # init.auth_status fetches the rule once before /me and never calls /me on failure
    assert len(rule_host_down) == expected_fetches
    assert me_calls == []


def test_me_scrape_user_retries_do_not_repeat_failed_rule_fetch(
    rule_host_down, monkeypatch
):
    expected_fetches = len({"xagler", *auth_requests.FALLBACK_SOURCES})
    monkeypatch.setattr(
        auth_requests.auth_file,
        "read_auth",
        lambda: {
            "sess": "sess-token",
            "auth_id": "42",
            "auth_uid": "",
            "x-bc": "xbc-token",
            "user_agent": "Mozilla/5.0",
        },
    )
    monkeypatch.setattr(
        me.manager,
        "Manager",
        SimpleNamespace(
            session=SimpleNamespace(
                get_ofsession=lambda **kw: ofsession.OFSessionManager(
                    retries=ME_RETRIES, wait_min=0, wait_max=0
                )
            )
        ),
    )

    def fail_if_http_sent(*args, **kwargs):
        raise AssertionError("HTTP request should not be sent without a signing rule")

    monkeypatch.setattr(ofsession.OFSessionManager, "_httpx_funct", fail_if_http_sent)

    with pytest.raises(auth_requests.DynamicRuleUnavailable):
        me.scrape_user()

    # sessionManager.requests must not retry DynamicRuleUnavailable across ME_RETRIES
    assert len(rule_host_down) == expected_fetches


# ----------------------------------------------------------------------
# Auth prompt choices
# ----------------------------------------------------------------------


class PromptAgain(Exception):
    """The auth prompt came back after the user left it."""


@pytest.fixture
def failed_auth(monkeypatch):
    """The auth check fails as bad auth; the auth prompt answers with `choice`."""
    monkeypatch.setattr(init, "auth_status", lambda: ("DOWN", None))
    monkeypatch.setattr(checkers.auth_file, "read_auth", lambda: {})
    calls = []

    def answer(choice):
        def make_auth(auth=None, include_main_menu=False):
            calls.append(include_main_menu)
            if len(calls) > 1:
                raise PromptAgain
            return None, choice

        monkeypatch.setattr(checkers.make, "make_auth", make_auth)
        return calls

    return answer


def test_quit_in_the_auth_prompt_quits(failed_auth):
    calls = failed_auth("quit")
    with pytest.raises(SystemExit):
        checkers.check_auth()
    assert len(calls) == 1


def test_main_in_the_auth_prompt_returns_to_the_main_menu(failed_auth, monkeypatch):
    calls = failed_auth("main")
    # main menu: pick an action and run it, then quit at the next main menu
    main_answers = iter(["action", "quit"])
    monkeypatch.setattr(menu.prompts, "main_prompt", lambda: next(main_answers))
    monkeypatch.setattr(menu.prompts, "action_prompt", lambda: "download")

    assert menu.main_menu_action() is True
    # the auth prompt offered "Go to Main Menu" and wasn't shown again
    assert calls == [True]
    assert next(main_answers, None) is None


# ----------------------------------------------------------------------
# Sign status output and auth file editing
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "status, shown, not_shown",
    [
        ("UP", "UP", "DOWN"),
        ("DOWN", "DOWN", "UP"),
        # a network or server problem says nothing about the auth
        ("UNAVAILABLE", "Couldn't check", "DOWN"),
    ],
)
def test_status_line(monkeypatch, status, shown, not_shown):
    printed = []
    monkeypatch.setattr(init, "getstatus", lambda: status)
    monkeypatch.setattr(
        init.console,
        "get_shared_console",
        lambda: type("Console", (), {"print": lambda self, text: printed.append(text)})(),
    )
    init.print_sign_status()
    assert len(printed) == 1
    assert shown in printed[0]
    assert not_shown not in printed[0]


def test_onlyfans_edit_auth_clears_my_info_cache_on_save(monkeypatch):
    cleared = []
    hidden = []
    monkeypatch.setattr(auth_file.sites, "is_fansly", lambda: False)
    monkeypatch.setattr(auth_file.auth_dict, "get_auth_dict", lambda: {"sess": "old"})
    monkeypatch.setattr(
        auth_file.make,
        "make_auth",
        lambda current, include_main_menu=False: ({"sess": "new", "x-bc": "new-bc"}, "saved"),
    )
    monkeypatch.setattr(auth_file, "hide_secrets", lambda auth: hidden.append(auth))
    monkeypatch.setattr(profile_data, "clear_my_info", lambda: cleared.append(True))
    monkeypatch.setattr(
        auth_file.console,
        "get_other_console",
        lambda: SimpleNamespace(print=lambda *a, **k: None),
    )

    result = auth_file.edit_auth()
    assert result == {"sess": "new", "x-bc": "new-bc"}
    assert cleared == [True]
    assert hidden == [{"sess": "new", "x-bc": "new-bc"}]


@pytest.mark.parametrize("choice", ["quit", "main"])
def test_onlyfans_edit_auth_keeps_my_info_cache_when_cancelled(monkeypatch, choice):
    cleared = []
    monkeypatch.setattr(auth_file.sites, "is_fansly", lambda: False)
    monkeypatch.setattr(auth_file.auth_dict, "get_auth_dict", lambda: {"sess": "old"})
    monkeypatch.setattr(
        auth_file.make,
        "make_auth",
        lambda current, include_main_menu=False: (None, choice),
    )
    monkeypatch.setattr(profile_data, "clear_my_info", lambda: cleared.append(True))

    assert auth_file.edit_auth() == choice
    assert cleared == []


def test_make_auth_attempt_masks_secrets_and_clears_my_info(monkeypatch, tmp_path):
    auth_path = tmp_path / "auth.json"
    hidden = []
    cleared = []
    monkeypatch.setattr(auth_make.common_paths, "get_auth_file", lambda: auth_path)
    monkeypatch.setattr(
        auth_make.prompts,
        "auth_prompt",
        lambda current: {
            "sess": "fresh-sess",
            "x-bc": "fresh-xbc",
            "auth_id": "42",
            "user_agent": "ua",
        },
    )
    monkeypatch.setattr(auth_make, "check_auth_warning", lambda auth: True)
    monkeypatch.setattr(
        auth_make.console_,
        "get_other_console",
        lambda: SimpleNamespace(print=lambda *a, **k: None),
    )
    monkeypatch.setattr(auth_file, "hide_secrets", lambda auth: hidden.append(dict(auth)))
    monkeypatch.setattr(profile_data, "clear_my_info", lambda: cleared.append(True))

    saved = auth_make._make_auth_attempt({}, "Enter Each Field Manually")
    assert saved["sess"] == "fresh-sess"
    assert auth_path.exists()
    assert cleared == [True]
    assert len(hidden) == 1
    assert hidden[0]["sess"] == "fresh-sess"
    assert hidden[0]["x-bc"] == "fresh-xbc"


def test_auth_schema_strips_cookie_name_prefixes():
    cleaned = auth_schema.auth_schema(
        {
            "sess": "sess=abc123",
            "auth_id": "auth_id=42",
            "auth_uid": "auth_uid_42=99",
            "user_agent": "Mozilla/5.0",
            "x-bc": "xbcval",
        }
    )
    assert cleaned["sess"] == "abc123"
    assert cleaned["auth_id"] == "42"
    assert cleaned["auth_uid"] == "99"


# ----------------------------------------------------------------------
# Auth data parsing and legacy cookie handling (ofscraper/utils/auth/data.py)
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "auth, expected",
    [
        ({}, ""),
        ({"sess": "modern-sess"}, "modern-sess"),
        ({"sess": "  sess=prefixed-sess\n"}, "prefixed-sess"),
        ({"cookie": "sess=legacy-sess; auth_id=42"}, "legacy-sess"),
        ({"auth": {"cookie": "sess=nested-sess; auth_id=42"}}, "nested-sess"),
        # Exact cookie-name matching: unrelated similar names must not match
        ({"cookie": "my_sess=bad; session=worse; sess=good"}, "good"),
        ({"cookie": "my_sess=bad; session=worse"}, ""),
        # Mixed top-level + partial legacy cookie: missing cookie must not clobber top-level
        ({"sess": "top-sess", "cookie": "auth_id=42; fp=abc"}, "top-sess"),
        ({"sess": "top-sess", "cookie": "my_sess=bad; auth_id=42"}, "top-sess"),
        ({"sess": "top-sess", "cookie": "sess=; auth_id=42"}, "top-sess"),
        # Value containing '=' is preserved intact via partition("=")
        ({"cookie": "flag; sess=tok=with=eq=="}, "tok=with=eq=="),
    ],
)
def test_get_session_parsing(auth, expected):
    assert auth_data.get_session(auth) == expected


@pytest.mark.parametrize(
    "auth, expected",
    [
        ({}, ""),
        ({"auth_id": "424242"}, "424242"),
        ({"auth_id": 424242}, "424242"),
        ({"auth_id": " auth_id=424242\n"}, "424242"),
        ({"cookie": "sess=abc; auth_id=424242"}, "424242"),
        ({"auth": {"cookie": "auth_id=777"}}, "777"),
        # Exact cookie-name matching
        ({"cookie": "other_auth_id=999; auth_id_extra=888; auth_id=42"}, "42"),
        ({"cookie": "other_auth_id=999; auth_id_extra=888"}, ""),
        # Mixed top-level + partial legacy cookie must not clobber top-level auth_id
        ({"auth_id": "42", "cookie": "sess=abc; fp=xyz"}, "42"),
        ({"auth_id": "42", "cookie": "other_auth_id=999; sess=abc"}, "42"),
        ({"auth_id": "42", "cookie": "auth_id=; sess=abc"}, "42"),
    ],
)
def test_get_id_parsing(auth, expected):
    assert auth_data.get_id(auth) == expected


@pytest.mark.parametrize(
    "auth, expected",
    [
        ({}, ""),
        ({"auth_uid": "plain_uid_1=2"}, "plain_uid_1=2"),
        ({"auth_uid": "auth_uid_42=val_with_under=eq=="}, "val_with_under=eq=="),
        ({"auth_uid_": "auth_uid_=val_2=3"}, "val_2=3"),
        ({"auth_uid_": "uid_only_value=9"}, "uid_only_value=9"),
        # Legacy cookie preserves '_' and '=' in UID values
        ({"cookie": "auth_uid=val_with_under=eq=="}, "val_with_under=eq=="),
        ({"cookie": "auth_uid_=val_with_under=eq=="}, "val_with_under=eq=="),
        ({"cookie": "auth_uid_42=val_with_under=eq=="}, "val_with_under=eq=="),
        ({"auth": {"cookie": "auth_uid_42=nested_uid=1"}}, "nested_uid=1"),
        # Exact cookie-name matching (auth_uid or auth_uid_*)
        ({"cookie": "my_auth_uid=bad; auth_uid2=worse; auth_uid_42=good_1=2"}, "good_1=2"),
        ({"cookie": "my_auth_uid=bad; auth_uid2=worse"}, ""),
        # Mixed top-level + partial legacy cookie must not clobber top-level auth_uid / auth_uid_
        ({"auth_uid": "top_uid=1", "cookie": "sess=abc; auth_id=42"}, "top_uid=1"),
        ({"auth_uid_": "top_uid_2=3", "cookie": "sess=abc; auth_id=42"}, "top_uid_2=3"),
        ({"auth_uid": "top_uid=1", "cookie": "my_auth_uid=bad; sess=abc"}, "top_uid=1"),
        ({"auth_uid": "top_uid=1", "cookie": "auth_uid_42=; sess=abc"}, "top_uid=1"),
        # Multi-account legacy cookie prefers the matching auth_id's auth_uid_<id>
        (
            {"cookie": "auth_id=42; auth_uid_99=other_uid; auth_uid_42=mine_1=2"},
            "mine_1=2",
        ),
        # Blank for this account: another account's isn't used
        ({"cookie": "auth_id=42; auth_uid_42=; auth_uid_99=other_uid"}, ""),
        ({"auth_id": "42", "auth_uid": "top_uid=1", "cookie": "auth_uid_42=; auth_uid_99=other_uid"}, "top_uid=1"),
        ({"cookie": "auth_id=42; auth_uid_42=; auth_uid=mine_1=2; auth_uid_99=other_uid"}, "mine_1=2"),
    ],
)
def test_get_uid_parsing(auth, expected):
    assert auth_data.get_uid(auth) == expected


def test_auth_schema_parses_legacy_cookie_string_safely():
    cleaned = auth_schema.auth_schema(
        {
            "cookie": (
                "my_sess=bad; session=worse; sess=real-sess; "
                "other_auth_id=999; auth_id=42; "
                "my_auth_uid=bad; auth_uid_42=uid_part_1=2==; "
                "fp=fp_token; lang=en"
            ),
            "x-bc": "xbc-token",
            "user_agent": "Mozilla/5.0",
        }
    )
    assert cleaned == {
        "sess": "real-sess",
        "auth_id": "42",
        "auth_uid": "uid_part_1=2==",
        "user_agent": "Mozilla/5.0",
        "x-bc": "xbc-token",
        "cookies": {
            "my_sess": "bad",
            "session": "worse",
            "other_auth_id": "999",
            "my_auth_uid": "bad",
            "fp": "fp_token",
            "lang": "en",
        },
    }


@pytest.mark.parametrize(
    "auth, expected",
    [
        ({"x_bc": "from_x_bc", "x-bc": "from_x-bc", "auth": {"x-bc": "n1", "x_bc": "n2"}}, "from_x_bc"),
        ({"x-bc": "from_x-bc", "auth": {"x-bc": "n1", "x_bc": "n2"}}, "from_x-bc"),
        ({"auth": {"x-bc": "nested_dash", "x_bc": "nested_under"}}, "nested_dash"),
        ({"auth": {"x_bc": "  nested_under\n"}}, "nested_under"),
        ({"auth": None}, ""),
        ({}, ""),
    ],
)
def test_x_bc_four_way_fallback(auth, expected):
    assert auth_data.x_bc(auth) == expected


@pytest.mark.parametrize(
    "auth, expected",
    [
        ({"user_agent": "  Mozilla/5.0 (Test)\n "}, "Mozilla/5.0 (Test)"),
        ({"user_agent": ""}, ""),
        ({"user_agent": None}, ""),
        ({}, ""),
    ],
)
def test_get_user_agent(auth, expected):
    assert auth_data.get_user_agent(auth) == expected


@pytest.mark.parametrize(
    "raw, expected",
    [
        (None, ""),
        ("", ""),
        ("   padded value   ", "padded value"),
        ("line1\nline2\n\nline3", "line1line2line3"),
        (" \t value \n ", "value"),
    ],
)
def test_fix_val(raw, expected):
    assert auth_data.fix_val(raw) == expected


def test_get_cookies_precedence_and_merging():
    # Explicit top-level cookies win over legacy cookie string; missing keys merge in
    merged = auth_data.get_cookies(
        {
            "cookies": {"fp": "modern-fp", "sess": "must-drop"},
            "cookie": "sess=ignored; auth_id=42; auth_uid_42=99; fp=legacy-fp; lang=en; bad_nl=a\nb",
        }
    )
    assert merged == {"fp": "modern-fp", "lang": "en"}

    # Nested auth.cookies and auth.cookie merge with the same precedence
    nested = auth_data.get_cookies(
        {
            "auth": {
                "cookies": {"csrf": "nested-csrf"},
                "cookie": "csrf=legacy-csrf; st=legacy-st; noequals",
            }
        }
    )
    assert nested == {"csrf": "nested-csrf", "st": "legacy-st"}

    # Non-dict auth returns empty dict
    assert auth_data.get_cookies(None) == {}
    assert auth_data.get_cookies("not-a-dict") == {}


def test_cookies_from_jar_non_callable_is_expired_fallback():
    now = 1_700_000_000
    jar = [
        # Non-callable is_expired -> falls back to expires comparison
        SimpleNamespace(
            name="session_cookie",
            value="keep-no-expiry",
            domain=".onlyfans.com",
            is_expired=None,
            expires=None,
        ),
        SimpleNamespace(
            name="future_cookie",
            value="keep-future",
            domain="onlyfans.com",
            is_expired=False,
            expires=now + 60,
        ),
        SimpleNamespace(
            name="boundary_expired",
            value="drop-at-now",
            domain=".onlyfans.com",
            is_expired=None,
            expires=now,
        ),
        SimpleNamespace(
            name="past_expired",
            value="drop-past",
            domain=".onlyfans.com",
            is_expired=None,
            expires=now - 10,
        ),
        # No is_expired attribute at all -> falls back to expires
        SimpleNamespace(
            name="no_method_active",
            value="keep-plain",
            domain="ONLYFANS.COM",
            expires=now + 120,
        ),
        # Callable is_expired takes precedence when present
        SimpleNamespace(
            name="callable_expired",
            value="drop-callable",
            domain=".onlyfans.com",
            is_expired=lambda ts: ts >= now,
            expires=now + 9999,
        ),
        # Non-OnlyFans domain is excluded even if unexpired
        SimpleNamespace(
            name="other_domain",
            value="drop-domain",
            domain=".example.com",
            is_expired=None,
            expires=now + 3600,
        ),
    ]

    assert auth_data.cookies_from_jar(jar, now=now) == {
        "session_cookie": "keep-no-expiry",
        "future_cookie": "keep-future",
        "no_method_active": "keep-plain",
    }
