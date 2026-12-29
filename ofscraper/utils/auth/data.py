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


def get_session(auth):
    val = None
    if auth.get("sess"):
        val = re.sub(r"^sess=", "", str(auth.get("sess")).strip())
    cookie = auth.get("auth", {}).get("cookie") or auth.get("cookie")
    if cookie:
        val = (
            next(filter(lambda x: x.find("sess") != -1, cookie.split(";")), "") or ""
        ).replace("sess=", "")
    return fix_val(val)


def get_id(auth):
    val = None
    if auth.get("auth_id"):
        val = re.sub(r"^auth_id=", "", str(auth.get("auth_id")).strip())
    cookie = auth.get("auth", {}).get("cookie") or auth.get("cookie")
    if cookie:
        val = (
            next(filter(lambda x: x.find("auth_id") != -1, cookie.split(";")), "") or ""
        ).replace("auth_id=", "")
    return fix_val(val)


def get_uid(auth):
    val = None
    if auth.get("auth_uid"):
        val = re.sub(r"^auth_uid[^=]*=", "", str(auth.get("auth_uid")).strip())
    elif auth.get("auth_uid_"):
        val = re.sub(r"^auth_uid[^=]*=", "", str(auth.get("auth_uid_")).strip())
    cookie = auth.get("auth", {}).get("cookie") or auth.get("cookie")
    if cookie:
        val = (
            next(filter(lambda x: x.find("auth_uid") != -1, cookie.split(";")), "")
            or ""
        )
        val = val.replace("auth_uid", "")
        val = re.sub("[=_]", "", val)
    return fix_val(val)


def x_bc(auth):
    val = (
        auth.get("x_bc")
        or auth.get("x-bc")
        or auth.get("auth", {}).get("x-bc")
        or auth.get("auth", {}).get("x_bc")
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
    cookie_str = (
        auth.get("auth", {}).get("cookie")
        if isinstance(auth.get("auth"), dict)
        else None
    ) or auth.get("cookie")
    if isinstance(cookie_str, str) and cookie_str.strip():
        parsed = {}
        for part in cookie_str.split(";"):
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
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
