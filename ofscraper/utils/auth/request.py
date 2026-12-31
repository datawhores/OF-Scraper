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

import base64
import hashlib
import json
import logging
import random
import re
import time
from urllib.parse import urlparse, urlsplit

import arrow
import httpx

import ofscraper.managers.manager as manager
import ofscraper.managers.sessionmanager.curl_transport as curl_transport
import ofscraper.utils.auth.data as auth_data
import ofscraper.utils.auth.file as auth_file
import ofscraper.utils.cache.cache as cache
import ofscraper.utils.const as const
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings
from ofscraper.utils.auth import site_rule

curr_auth = None
last_check = None
# the last fetch: the source that gave the rule (None if none did), and
# (source, reason) for each that didn't, for `ofscraper doctor --online`
last_attempt = {"used": None, "failed": []}
# rules OnlyFans refused while another source's worked: not used again until
# their source sends a different one
rejected_rules = []

# tried in order when the chosen source fails or gives an unusable rule:
# all three gave a rule OnlyFans accepted in a live check on 2026-11-19,
# listed from the most recently updated
FALLBACK_SOURCES = ["digitalcriminals", "rafa", "xagler"]
# after all of those: the rule OnlyFans' own site had at the last login in a
# browser window (site_rule.py)
LAST_RESORT = "saved"


class DynamicRuleUnavailable(Exception):
    """No dynamic rule source gave a rule that can sign requests.

    This says nothing about the auth: the rule hosts couldn't be reached,
    had an error, or sent a rule that can't be used.
    """

    def __init__(self, failures):
        self.failures = list(failures)
        reasons = "; ".join(
            f"{source}: {failure_reason(e)}" for source, e in self.failures
        )
        super().__init__(
            "Couldn't get a usable dynamic rule to sign requests"
            + (f" ({reasons})" if reasons else "")
            + ". This isn't a problem with your auth. Check your connection or "
            "VPN, try another dynamic rule, or try again later."
        )


def _error_host(e) -> str:
    try:
        req = getattr(e, "request", None)
        url = getattr(req, "url", None)
        if not url:
            resp = getattr(e, "response", None)
            url = getattr(resp, "url", None)
        if url:
            host = getattr(url, "host", None)
            if host:
                return host
            parsed = urlsplit(str(url)).hostname
            if parsed:
                return parsed
    except (AttributeError, RuntimeError, ValueError):
        pass
    return "the rule host"


def failure_reason(e):
    """A short reason a source gave no rule, for messages."""
    if isinstance(e, UnusableDynamicRule):
        return str(e)
    host = (
        _error_host(e)
        if isinstance(e, (httpx.HTTPError, curl_transport.CurlError))
        else "the rule host"
    )
    curl_status = curl_transport.http_status(e)
    if isinstance(e, httpx.HTTPStatusError):
        return f"{host} returned {e.response.status_code}"
    if curl_status is not None:
        return f"{host} returned {curl_status}"
    if isinstance(e, httpx.TimeoutException) or curl_transport.is_timeout_error(e):
        return f"couldn't reach {host} (timed out)"
    if isinstance(e, curl_transport.CurlCertificateVerifyError):
        detail = " ".join(str(e).split())[:200]
        return (
            f"couldn't verify the certificate of {host} ({detail})"
            if detail
            else f"couldn't verify the certificate of {host}"
        )
    if isinstance(e, (httpx.TransportError, curl_transport.CurlError)):
        # the same check as the auth check's message (data/api/init.py)
        from ofscraper.data.api.init import _cert_error

        cert_error = _cert_error(e)
        if cert_error:
            return (
                f"couldn't verify the certificate of {host} "
                f"({cert_error.verify_message})"
            )
        return f"couldn't reach {host} (connection failed)"
    if isinstance(e, json.JSONDecodeError):
        return "the reply isn't JSON"
    return str(e) or type(e).__name__


def _fetch_rule(source):
    """The checked rule from one source; raises if it gives none."""
    return {
        "manual": get_request_auth_dynamic_rule_manual,
        "generic": get_request_auth_generic,
        "xagler": get_request_auth_xagler,
        "rafa": get_request_auth_rafa,
        "digitalcriminals": get_request_auth_digitalcriminals,
        LAST_RESORT: get_request_auth_saved,
    }[source]()


def read_request_auth():
    request_auth = {
        "static_param": "",
        "format": "",
        "checksum_indexes": [],
        "checksum_constant": "0",
    }

    # get_request_auth returns a checked rule or raises
    (*values,) = get_request_auth()

    request_auth.update(zip(request_auth.keys(), values))
    return request_auth


def get_request_auth():
    global curr_auth
    global last_check
    if not last_check:
        pass
    elif curr_auth and (
        arrow.now().float_timestamp - last_check.float_timestamp
    ) < of_env.getattr("THIRTY_EXPIRY"):
        return curr_auth
    dynamic = settings.get_settings().dynamic_rules
    dynamic = const.DYNAMIC_ALIASES.get(dynamic, dynamic)
    source = None
    # (source, error) for each source that gave no usable rule
    failures = []
    if of_env.getattr("DYNAMIC_RULE_MANUAL") and dynamic in {"manual"}:
        source = "manual"
    elif of_env.getattr("DYNAMIC_GENERIC_URL") and dynamic in {"generic"}:
        source = "generic"
    elif (dynamic) in {"xagler", "rafa", "digitalcriminals"}:
        source = dynamic
    elif dynamic == "manual":
        failures.append((dynamic, ValueError("OFSC_DYNAMIC_RULE_MANUAL isn't set")))
    elif dynamic == "generic":
        failures.append((dynamic, ValueError("OF_DYNAMIC_GENERIC_URL isn't set")))
    elif dynamic:
        # e.g. a name OFSC_DYNAMIC_OPTIONS still lists: the switch to a
        # fallback is logged with this reason
        removed = const.REMOVED_DYNAMIC_RULES.get(str(dynamic).lower())
        failures.append(
            (
                dynamic,
                ValueError(
                    f"removed because {removed}"
                    if removed
                    else "not a known dynamic rule"
                ),
            )
        )
    # the chosen source first; the fallbacks only if it gives no usable rule
    sources = [source] if source else []
    sources += [name for name in FALLBACK_SOURCES if name != source]
    sources.append(LAST_RESORT)
    auth = None
    for name in sources:
        try:
            rule = _fetch_rule(name)
            if rule in rejected_rules:
                raise UnusableDynamicRule("OnlyFans refused this rule")
            auth = rule
        except Exception as e:
            failures.append((name, e))
            continue
        if failures:
            logging.getLogger("shared").info(
                f"Using the {name} dynamic rule instead ("
                + "; ".join(f"{s}: {failure_reason(err)}" for s, err in failures)
                + ")"
            )
        # while rules are being tried at the login check, it isn't known yet
        # whether they or the login are wrong: with_other_rules warns
        if name == LAST_RESORT and not rejected_rules:
            _ask_for_new_rules()
        break
    last_attempt["used"] = name if auth is not None else None
    last_attempt["failed"] = [(s, failure_reason(err)) for s, err in failures]
    if auth is None:
        # not cached, so the next request tries again. The last error is
        # chained for the debug log's traceback
        raise DynamicRuleUnavailable(failures) from (
            failures[-1][1] if failures else None
        )
    cache.set("api_onlyfans_sign", auth, of_env.getattr("THIRTY_EXPIRY"))
    curr_auth = auth
    last_check = arrow.now()
    return auth


def _ask_for_new_rules():
    """The saved rule works until OnlyFans stops accepting it, so there's time
    to publish or choose other rules before anyone is locked out."""
    logging.getLogger("shared").warning(
        "None of the published dynamic rules could be used, so the one saved "
        "at your last browser login is used. OF-Scraper keeps working. Please "
        "report this, so that the published rules are brought up to date"
    )


def with_other_rules(check, refused):
    """The login check's answer with the first other source's rule OnlyFans
    accepts, or None when it refuses them all (or they're all the same rule):
    then the rules aren't the problem, and the first one is used again.

    ``check`` sends the login check; ``refused`` tells from its error whether
    the rule may be the cause. Another error is raised, with the first rule
    back in use."""
    global curr_auth
    first, before = curr_auth, dict(last_attempt)
    source = before["used"]
    if first is None:
        return None
    tried = []
    answer = None
    try:
        while curr_auth is not None:
            tried.append(curr_auth)
            rejected_rules.append(curr_auth)
            curr_auth = None
            try:
                get_request_auth()
            except DynamicRuleUnavailable:
                break
            try:
                answer = check()
                break
            except Exception as e:
                if not refused(e):
                    raise
    finally:
        if answer is None:
            for rule in tried:
                rejected_rules.remove(rule)
            curr_auth = first
            last_attempt.update(before)
    if answer is not None:
        logging.getLogger("shared").warning(
            f"OnlyFans refused the {source} dynamic rule, so the "
            f"{last_attempt['used']} one is used. Your login is fine"
            if answer.get("isAuth")
            else f"OnlyFans refused the {source} dynamic rule, so the "
            f"{last_attempt['used']} one is used"
        )
        if last_attempt["used"] == LAST_RESORT:
            _ask_for_new_rules()
    return answer


def get_request_auth_dynamic_rule_manual():
    content = of_env.getattr("DYNAMIC_RULE_MANUAL")
    # OFSC_DYNAMIC_RULE_MANUAL arrives as text: the rule's JSON
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except json.JSONDecodeError as E:
            raise ValueError(
                f"OFSC_DYNAMIC_RULE_MANUAL is not valid JSON: {E}"
            ) from E
    if not isinstance(content, dict):
        raise ValueError(
            "OFSC_DYNAMIC_RULE_MANUAL must be a JSON object holding the rule"
        )
    return request_auth_helper_picker(content)


def _fetch_dynamic_rule(url_key, name):
    logging.getLogger("shared").debug(f"getting new signature with {name}")
    with manager.Manager.session.get_session(
        retries=of_env.getattr("GIT_NUM_TRIES"),
        wait_min=of_env.getattr("GIT_MIN_WAIT"),
        wait_max=of_env.getattr("GIT_MAX_WAIT"),
    ) as c:
        with c.requests(
            of_env.getattr(url_key),
        ) as r:
            content = r.json_()
            return request_auth_helper_picker(content)


def get_request_auth_generic():
    return _fetch_dynamic_rule("DYNAMIC_GENERIC_URL", "generic")


def get_request_auth_xagler():
    return _fetch_dynamic_rule("XAGLER_URL", "xagler")


def get_request_auth_rafa():
    return _fetch_dynamic_rule("RAFA_URL", "rafa")


def get_request_auth_digitalcriminals():
    return _fetch_dynamic_rule("DIGITALCRIMINALS", "digitalcriminals")


def get_request_auth_saved():
    return request_auth_helper_picker(site_rule.saved())


class UnusableDynamicRule(Exception):
    """The dynamic rule's content can't be used to sign requests."""


RULE_KEYS = ["static_param", "format", "checksum_indexes", "checksum_constant"]
SUFFIX_RULE_KEYS = [
    "static_param",
    "prefix",
    "suffix",
    "checksum_indexes",
    "checksum_constant",
]
# The first field of the sign in rules that are complete but that OnlyFans no
# longer accepts, so a generic URL or manual rule still set to one is caught.
# 26974 is a rule from 2024 that OnlyFans rejects
OBSOLETE_RULE_PREFIXES = {"26974"}


# create_sign() fills the format in for every request. Rules come from public
# repositories, and anything but the two plain places could ask for gigabytes of
# padding or put another header in the request.
RULE_FORMAT = re.compile(r"[\w.-]{1,64}:\{\}:\{:x\}:[\w.-]{1,64}", re.ASCII)


def _rule_format(content):
    if content.get("suffix"):
        return f"{content['prefix']}:{{}}:{{:x}}:{content['suffix']}"
    return str(content["format"])


def _rule_prefix(content):
    if content.get("suffix"):
        return str(content["prefix"])
    return str(content["format"]).split(":")[0]


def check_rule(content):
    if not isinstance(content, dict):
        found = "null" if content is None else type(content).__name__
        problem = f"expected a JSON object, got {found}"
    else:
        keys = SUFFIX_RULE_KEYS if content.get("suffix") else RULE_KEYS
        missing = [key for key in keys if key not in content]
        if missing:
            problem = f"missing {', '.join(missing)}"
        elif _rule_prefix(content) in OBSOLETE_RULE_PREFIXES:
            problem = "obsolete, OnlyFans no longer accepts it"
        elif not RULE_FORMAT.fullmatch(_rule_format(content)):
            problem = "its format isn't one that signs a request"
        else:
            return
    raise UnusableDynamicRule(f"unusable rule: {problem}")


def request_auth_helper_picker(content):
    check_rule(content)
    if content.get("suffix"):
        return request_auth_helper(content)
    else:
        return request_auth_helper_alt_format(content)


def request_auth_helper_alt_format(content):
    static_param = content["static_param"]
    fmt = content["format"]
    checksum_indexes = content["checksum_indexes"]
    checksum_constant = content["checksum_constant"]
    return (static_param, fmt, checksum_indexes, checksum_constant)


def request_auth_helper(content):
    static_param = content["static_param"]
    fmt = _rule_format(content)
    checksum_indexes = content["checksum_indexes"]
    checksum_constant = content["checksum_constant"]
    return (static_param, fmt, checksum_indexes, checksum_constant)


def make_headers():
    if settings.get_settings().anon:
        return make_anon_headers()
    else:
        return make_login_headers()


def make_anon_headers():
    return {
        "accept": "application/json, text/plain, */*",
        "app-token": of_env.getattr("APP_TOKEN"),
        "x-bc": generate_xbc(),
        "referer": "https://onlyfans.com",
        "user-id": "0",
        "user-agent": of_env.getattr("ANON_USERAGENT"),
    }


def make_login_headers():
    auth = auth_file.read_auth()
    headers = {
        "accept": "application/json, text/plain, */*",
        "app-token": of_env.getattr("APP_TOKEN"),
        "user-id": auth["auth_id"],
        "x-bc": auth["x-bc"],
        "referer": "https://onlyfans.com",
        "user-agent": auth["user_agent"],
    }
    return headers


def add_cookies():
    if settings.get_settings().anon:
        return None
    auth = auth_file.read_auth()
    cookies = auth_data.extra_cookies(auth.get("cookies"))
    cookies.update({"sess": auth["sess"]})
    cookies.update({"auth_id": auth["auth_id"]})
    cookies.update({"auth_uid_": auth["auth_uid"] or auth["auth_id"]})
    return cookies


def get_cookies_str():
    auth = auth_file.read_auth()
    return f"auth_id={auth['auth_id']};sess={auth['sess']};"


def create_sign(link, headers):
    """
    credit: DC and hippothon
    """
    if settings.get_settings().anon:
        return create_anon_sign(link, headers)
    else:
        return create_login_sign(link, headers)


def create_anon_sign(link, headers):
    return create_login_sign(link, headers)


def create_login_sign(link, headers):
    content = read_request_auth()
    time2 = str(round(time.time() * 1000))

    path = urlparse(link).path
    query = urlparse(link).query
    path = path if not query else f"{path}?{query}"

    static_param = content["static_param"]

    a = [static_param, time2, path, headers["user-id"]]
    msg = "\n".join(a)

    message = msg.encode("utf-8")
    hash_object = hashlib.sha1(message, usedforsecurity=False)
    sha_1_sign = hash_object.hexdigest()
    sha_1_b = sha_1_sign.encode("ascii")

    checksum_indexes = content["checksum_indexes"]
    checksum_constant = content["checksum_constant"]
    checksum = sum(sha_1_b[i] for i in checksum_indexes) + checksum_constant

    final_sign = content["format"].format(sha_1_sign, abs(checksum))

    headers.update({"sign": final_sign, "time": time2})
    return headers


def generate_xbc():
    """Generates a token based on current time, random numbers, and user agent.

    Returns:
      A string containing the generated token.
    """
    parts = [
        int(time.time() * 1000),  # Milliseconds since epoch
        int(1e12 * random.random()),
        int(1e12 * random.random()),
        of_env.getattr("ANON_USERAGENT"),
    ]
    msg = ".".join(
        [base64.b64encode(str(p).encode("utf-8")).decode("utf-8") for p in parts]
    )
    token = hashlib.sha1(msg.encode("utf-8"), usedforsecurity=False).hexdigest()
    return token
