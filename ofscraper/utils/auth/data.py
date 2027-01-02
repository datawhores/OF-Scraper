import http.cookies
import re
import time

# RFC 6265 token (cookie-name): US-ASCII printable chars excluding separators and CTLs.
_COOKIE_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
# RFC 6265 cookie-value: *cookie-octet or DQUOTE *cookie-octet DQUOTE.
_COOKIE_OCTET = r"\x21\x23-\x2B\x2D-\x3A\x3C-\x5B\x5D-\x7E"
_COOKIE_VALUE_RE = re.compile(rf"^(?:[{_COOKIE_OCTET}]+|\"[{_COOKIE_OCTET}]+\")$")
_RESERVED_COOKIE_NAMES = frozenset(http.cookies.Morsel._reserved)
_ONLYFANS_COOKIE_DOMAINS = frozenset({"onlyfans.com", ".onlyfans.com"})


def _legacy_cookie_str(auth) -> str | None:
    nested = auth.get("auth")
    cookie = nested.get("cookie") if isinstance(nested, dict) else None
    cookie = cookie or auth.get("cookie")
    return cookie if isinstance(cookie, str) else None


def _find_legacy_cookie(cookie: str, match) -> str | None:
    for part in cookie.split(";"):
        name, sep, value = part.partition("=")
        if not sep:
            continue
        if match(name.strip()):
            cleaned = fix_val(value)
            if cleaned:
                return cleaned
    return None


def get_session(auth):
    val = None
    if auth.get("sess"):
        val = re.sub(r"^sess=", "", str(auth.get("sess")).strip())
    cookie = _legacy_cookie_str(auth)
    if cookie:
        found = _find_legacy_cookie(cookie, lambda name: name == "sess")
        if found is not None:
            val = found
    return fix_val(val)


def get_id(auth):
    val = None
    if auth.get("auth_id"):
        val = re.sub(r"^auth_id=", "", str(auth.get("auth_id")).strip())
    cookie = _legacy_cookie_str(auth)
    if cookie:
        found = _find_legacy_cookie(cookie, lambda name: name == "auth_id")
        if found is not None:
            val = found
    return fix_val(val)


def get_uid(auth):
    val = None
    if auth.get("auth_uid"):
        val = re.sub(r"^auth_uid(?:_[^=]*)?=", "", str(auth.get("auth_uid")).strip())
    elif auth.get("auth_uid_"):
        val = re.sub(r"^auth_uid(?:_[^=]*)?=", "", str(auth.get("auth_uid_")).strip())
    cookie = _legacy_cookie_str(auth)
    if cookie:
        auth_id = get_id(auth)
        found = (
            _find_legacy_cookie(cookie, lambda name: name == f"auth_uid_{auth_id}")
            if auth_id
            else None
        )
        if found is None:
            # with one for this account, though blank, the others are another account's
            own = bool(auth_id) and any(
                part.partition("=")[0].strip() == f"auth_uid_{auth_id}" for part in cookie.split(";")
            )
            found = _find_legacy_cookie(
                cookie,
                lambda name: name == "auth_uid" or (not own and name.startswith("auth_uid_")),
            )
        if found is not None:
            val = found
    return fix_val(val)


def x_bc(auth):
    raw_nested = auth.get("auth")
    nested = raw_nested if isinstance(raw_nested, dict) else {}
    val = (
        auth.get("x_bc")
        or auth.get("x-bc")
        or nested.get("x-bc")
        or nested.get("x_bc")
        or ""
    )
    return fix_val(val)


def get_user_agent(auth):
    val = auth.get("user_agent", "") or ""
    return fix_val(val)


def _valid_cookie_name(name: str) -> bool:
    return (
        bool(_COOKIE_NAME_RE.fullmatch(name))
        and name.lower() not in _RESERVED_COOKIE_NAMES
    )


def _valid_cookie_value(value: str) -> bool:
    return bool(_COOKIE_VALUE_RE.fullmatch(value))


def is_onlyfans_cookie_domain(domain) -> bool:
    return isinstance(domain, str) and domain.strip().lower() in _ONLYFANS_COOKIE_DOMAINS


def cookies_from_jar(jar, *, now=None) -> dict:
    """Extract active OnlyFans cookies from a cookie jar, excluding other domains and expired cookies."""
    current = time.time() if now is None else now
    cookies = {}
    for cookie in jar:
        if not is_onlyfans_cookie_domain(getattr(cookie, "domain", None)):
            continue
        is_expired = getattr(cookie, "is_expired", None)
        if callable(is_expired):
            if is_expired(current):
                continue
        else:
            expires = getattr(cookie, "expires", None)
            if expires is not None and expires <= current:
                continue
        cookies[cookie.name] = cookie.value
    return cookies


def extra_cookies(raw_cookies):
    """Non-core OnlyFans browser cookies, excluding sess/auth_id/auth_uid* and invalid RFC 6265 entries."""
    if not isinstance(raw_cookies, dict):
        return {}
    out = {}
    for key, value in raw_cookies.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        name = key.strip(" \t")
        if (
            not name
            or name in {"sess", "auth_id", "auth_uid"}
            or name.startswith("auth_uid_")
            or not _valid_cookie_name(name)
        ):
            continue
        cleaned = value.strip(" \t")
        if _valid_cookie_value(cleaned):
            out[name] = cleaned
    return out


def get_cookies(auth):
    """Extra browser cookies stored in auth.json (or parsed from a legacy cookie string)."""
    if not isinstance(auth, dict):
        return {}
    raw = auth.get("cookies")
    if not isinstance(raw, dict):
        raw = auth.get("auth", {}).get("cookies") if isinstance(auth.get("auth"), dict) else None
    out = extra_cookies(raw)
    cookie_str = _legacy_cookie_str(auth)
    if cookie_str and cookie_str.strip():
        parsed = {}
        for part in cookie_str.split(";"):
            name, sep, value = part.partition("=")
            if not sep:
                continue
            parsed[name] = value
        for key, value in extra_cookies(parsed).items():
            out.setdefault(key, value)
    return out


def fix_val(value):
    value = value or ""
    value = value.strip()
    value = re.sub("^ +", "", value)
    value = re.sub(" +$", "", value)
    value = re.sub("\n+", "", value)
    return value
