"""Auth values are masked in logs by name, not only when auth.json holds them,
and the home folder name is masked only as a whole name."""

import base64
import contextlib
import logging
import sys
from http.cookies import SimpleCookie
from types import SimpleNamespace

import pytest

import ofscraper.data.api.me as onlyfans_me
import ofscraper.managers.sessionmanager.cert as cert
import ofscraper.sites.fansly.me as fansly_me
import ofscraper.utils.logs.utils.sensitive as sensitive
from ofscraper.utils.logs.classes.classes import DiscordFormatter, LogFileFormatter

# values auth.json doesn't hold, so masking by value can't catch them
NEW_SESS = "NewSessionFromSetCookie0123456789abcdef"
AUTH_ID = "246813579"
AUTH_UID = "uid_0123456789abcdef"
XBC = "UnknownXbcValue0123456789abcdef"
FP = "fingerprint0123456789abcdef"
ST = "stValue0123456789abcdef"
CSRF = "csrfToken0123456789"
HASH = "authHash0123456789"
CF_POLICY = "eyJTdGF0ZW1lbnQiOiJtYWRlLXVwIn0_"
CF_SIG = "MadeUpSignature0123~abc"
CF_KEY = "KMADEUPKEYPAIR0"
DEVICE_ID = "987654321012345678"
SESSION_ID = "876543210123456789"
PROXY_USER = "proxyuser42"
PROXY_PASS = "Pr0xy:Passw0rd"
HOOK_TOKEN = "Made-Up_Webhook0123456789"
WEBHOOK = f"https://discord.com/api/webhooks/1122334455/{HOOK_TOKEN}"
TOKEN = "MadeUpToken0123456789+/abc"
PSSH = "AAAAMnBzc2gAAAAA7e+LqXnWSs6jyCfc1R0h7QAAABISEAAAAAAAAAAAAAAAAAAAAAA="
SIZES = (50, 255, 256, 300, 4096, 65535)  # of a box, which starts with it
LONG_PSSH = [base64.b64encode(size.to_bytes(4, "big") + b"pssh" + bytes(40)).decode() for size in SIZES]
SHORT_IPV6 = ["fe80::1", "fc00::1", "2600::1", "2001:db8::", "2001:db8:0:1::", "::ffff:192.0.2.33"]


def _simple_cookie():
    jar = SimpleCookie()
    for name, value in [
        ("sess", NEW_SESS), ("auth_id", AUTH_ID), (f"auth_uid_{AUTH_ID}", AUTH_UID),
        ("fp", FP), ("st", ST), ("csrf", CSRF), ("auth_hash", HASH),
        ("CloudFront-Policy", CF_POLICY), ("CloudFront-Signature", CF_SIG),
        ("CloudFront-Key-Pair-Id", CF_KEY),
    ]:
        jar[name] = value
    return jar


@pytest.fixture(autouse=True)
def clean_patterns(monkeypatch):
    monkeypatch.setattr(sensitive, "_USER_ADDED_PATTERNS", {})
    monkeypatch.setattr(sensitive.paths, "get_username", lambda: None)


def formatted(formatter, msg):
    record = logging.LogRecord("shared", logging.DEBUG, __file__, 1, msg, None, None)
    return formatter.format(record)


# (log line, the secrets in it, the labels that must replace them)
LEAKS = [
    # a new session cookie OnlyFans sends back
    (f"set-cookie: sess={NEW_SESS}; path=/; secure", [NEW_SESS], ["sess={sess}"]),
    # the cookie header of a failed request, as the header dump logs it
    (
        "requests headers "
        + str({"cookie": f"sess={NEW_SESS}; auth_id={AUTH_ID}; auth_uid_{AUTH_ID}={AUTH_UID}"}),
        [NEW_SESS, AUTH_ID, AUTH_UID],
        ["sess={sess}", "auth_id={hidden}", "auth_uid={hidden}"],
    ),
    # header and cookie dicts
    (
        "requests headers " + str({"x-bc": XBC, "user-id": AUTH_ID, "user-agent": "ua"}),
        [XBC, AUTH_ID],
        ["'x-bc': '{x-bc}'", "'user-id': '{hidden}'", "'user-agent': 'ua'"],
    ),
    (
        "cookies " + str({"sess": NEW_SESS, "auth_id": int(AUTH_ID), f"auth_uid_{AUTH_ID}": AUTH_UID}),
        [NEW_SESS, AUTH_ID, AUTH_UID],
        ["'sess': '{sess}'", "'auth_id': {hidden}", "'auth_uid': '{hidden}'"],
    ),
    # JSON
    ('{"sess":"' + NEW_SESS + '","auth_id":"' + AUTH_ID + '"}', [NEW_SESS, AUTH_ID], ['"sess":"{sess}"']),
    # a header line, and the equals form of a query string
    (f"x-bc: {XBC}\nUser-Id: {AUTH_ID}", [XBC, AUTH_ID], ["x-bc: {x-bc}", "User-Id: {hidden}"]),
    (f"?x-bc={XBC}&user-id={AUTH_ID}", [XBC, AUTH_ID], ["x-bc={x-bc}", "user-id={hidden}"]),
    # the auth_uniq_<user id> cookie, set-cookie and dict form
    (
        f"set-cookie: auth_uniq_{AUTH_ID}={AUTH_UID}; path=/ "
        + str({f"auth_uniq_{AUTH_ID}": AUTH_UID}),
        [AUTH_ID, AUTH_UID],
        ["auth_uniq={hidden}", "'auth_uniq': '{hidden}'"],
    ),
    # cookies OnlyFans sets, which the cookie jar sends back
    (
        f"set-cookie: fp={FP}; path=/ set-cookie: st={ST}; path=/ "
        + str({"cookie": f"sess={NEW_SESS}; fp={FP}; st={ST}; csrf={CSRF}; auth_hash={HASH}"}),
        [NEW_SESS, FP, ST, CSRF, HASH],
        ["fp={hidden}", "st={hidden}", "csrf={hidden}", "auth_hash={hidden}"],
    ),
    (
        "cookies " + str({"fp": FP, "st": ST, "csrf": CSRF}) + ' {"auth_hash":"' + HASH + '"}',
        [FP, ST, CSRF, HASH],
        ["'fp': '{hidden}'", "'st': '{hidden}'", "'csrf': '{hidden}'", '"auth_hash":"{hidden}"'],
    ),
    # the CloudFront cookies of a signed stream: a Cookie header and a dict
    (
        f"Cookie: CloudFront-Policy={CF_POLICY}; CloudFront-Signature={CF_SIG}; "
        f"CloudFront-Key-Pair-Id={CF_KEY}",
        [CF_POLICY, CF_SIG, CF_KEY],
        ["CloudFront-Policy={hidden}", "CloudFront-Signature={hidden}", "CloudFront-Key-Pair-Id={hidden}"],
    ),
    (
        "cookies "
        + str({"CloudFront-Policy": CF_POLICY, "CloudFront-Signature": CF_SIG, "CloudFront-Key-Pair-Id": CF_KEY}),
        [CF_POLICY, CF_SIG, CF_KEY],
        ["'CloudFront-Policy': '{hidden}'", "'CloudFront-Key-Pair-Id': '{hidden}'"],
    ),
    # a SimpleCookie repr (aiohttp's response.cookies): name='value'
    (
        "response cookies " + repr(_simple_cookie()),
        [NEW_SESS, AUTH_ID, AUTH_UID, FP, ST, CSRF, HASH, CF_POLICY, CF_SIG, CF_KEY],
        ["sess='{sess}'", "auth_id='{hidden}'", "auth_uid='{hidden}'", "fp='{hidden}'",
         "st='{hidden}'", "csrf='{hidden}'", "auth_hash='{hidden}'", "CloudFront-Signature='{hidden}'"],
    ),
    # Fansly's device and session IDs: header dict, JSON, header line, query
    (
        "requests headers " + str({"fansly-client-id": DEVICE_ID, "fansly-session-id": SESSION_ID}),
        [DEVICE_ID, SESSION_ID],
        ["'fansly-client-id': '{hidden}'", "'fansly-session-id': '{hidden}'"],
    ),
    (
        '{"fansly-client-id":"' + DEVICE_ID + '","fansly-session-id":' + SESSION_ID + "}",
        [DEVICE_ID, SESSION_ID],
        ['"fansly-client-id":"{hidden}"', '"fansly-session-id":{hidden}'],
    ),
    (
        f"Fansly-Client-Id: {DEVICE_ID}\nfansly-session-id: {SESSION_ID} "
        f"?fansly-client-id={DEVICE_ID}&x=1",
        [DEVICE_ID, SESSION_ID],
        ["Fansly-Client-Id: {hidden}", "fansly-session-id: {hidden}", "fansly-client-id={hidden}&x=1"],
    ),
    # a proxy's login, as OFSC_PROXY and errors that name the proxy have it
    (
        f"proxy http://{PROXY_USER}:{PROXY_PASS}@proxy.example.invalid:3128 refused: 407 "
        f"proxy='https://{PROXY_USER}@proxy.example.invalid'",
        [PROXY_USER, PROXY_PASS],
        ["http://{hidden}@proxy.example.invalid:3128", "'https://{hidden}@proxy.example.invalid'"],
    ),
    # a raw "@" in the password: the login ends at the last "@" before the host
    (
        "proxy http://user:p@ss@host:8080 refused",
        ["user", "p@ss", "ss@"],
        ["http://{hidden}@host:8080"],
    ),
    # the Discord webhook: whoever has the address can post to the channel
    (
        f"config {{'discord': '{WEBHOOK}'}} and POST {WEBHOOK} failed",
        [HOOK_TOKEN, "1122334455"],
        ["'discord': '{hidden}'", "https://discord.com/api/webhooks/{hidden}"],
    ),
    (
        f"see https://canary.discordapp.com/api/v10/webhooks/1122334455/{HOOK_TOKEN}?wait=true",
        [HOOK_TOKEN, "1122334455"],
        ["/webhooks/{hidden}?wait=true"],
    ),
    # a token this run never read from auth.json, by its header's name
    (
        "requests headers " + str({"authorization": TOKEN, "Proxy-Authorization": f"Basic {TOKEN}"}),
        [TOKEN],
        ["'authorization': '{hidden}'", "'Proxy-Authorization': '{hidden}'"],
    ),
    (
        f'{{"authorization_token":"{TOKEN}"}} Authorization: Bearer {TOKEN}',
        [TOKEN],
        ['"authorization_token":"{hidden}"', "Authorization: {hidden}"],
    ),
    ("set-cookie: __cf_bm=" + TOKEN + "; path=/", [TOKEN], ["__cf_bm={hidden}"]),
    (
        "from 2001:db8:85a3:8d3:1319:8a2e:370:7348 and [2001:db8::8a2e:7334]:443",
        ["85a3", "8a2e", "7334"],
        ["from {ip_address} and [{ip_address}]:443"],
    ),
    ("init data " + PSSH, [PSSH], ["init data pssh_code"]),
    *[(f"init data {pssh}", [pssh], ["init data pssh_code"]) for pssh in LONG_PSSH],
    *[(f"from {ip}: refused, address:{ip}", [ip], ["from {ip_address}: refused, address:{ip_address}"]) for ip in SHORT_IPV6],
    # the token without quotes, in quotes after a name that has none, and with other schemes
    (
        f"authorization_token: {TOKEN} authorization_token={TOKEN}",
        [TOKEN],
        ["authorization_token: {hidden} authorization_token={hidden}"],
    ),
    (f"authorization: \"{TOKEN}\" authorization_token='{TOKEN}'", [TOKEN], ['authorization: "{hidden}"', "='{hidden}'"]),
    (f"Authorization: Token {TOKEN} next", [TOKEN], ["Authorization: {hidden} next"]),
    (f'Authorization: Digest username="ann", response="{TOKEN}"\nnext', [TOKEN, "ann"], ["Authorization: {hidden}\nnext"]),
    (
        f'{{"url":"https:\\/\\/discord.com\\/api\\/webhooks\\/1122334455\\/{HOOK_TOKEN}"}} discord: {WEBHOOK}',
        [HOOK_TOKEN, "1122334455"],
        ['webhooks\\/{hidden}"}', "discord: https://discord.com/api/webhooks/{hidden}"],
    ),
]


@pytest.mark.parametrize("formatter", [LogFileFormatter, DiscordFormatter])
@pytest.mark.parametrize("line, secrets, labels", LEAKS)
def test_auth_values_are_masked_by_name(formatter, line, secrets, labels):
    out = formatted(formatter(), line)
    for secret in secrets:
        assert secret not in out
    for label in labels:
        assert label in out
    assert "LOGGING ERROR" not in out


@pytest.mark.parametrize(
    "line",
    [
        "assess=3 sessions remaining, session=ok",
        "the user-id is checked; x-bc header set",
        "the user-id: header is missing",
        "posted by a creator: 'subscribers': 12",
        "first=1, test=2, fps=30, list='st'",
        "no fansly-client-id header yet, the fansly-session-id is unknown",
        "mail a creator at someone@example.invalid, see https://example.invalid/a@b",
        "2026-01-02 03:04:05 took 01:02:03, level::name, 12:34:56:78 frames",
        "a::b and dead::beef, done:: 1:2:3",
        "the authorization failed; discord is off, see https://discord.com/channels/1/2",
    ],
)
def test_ordinary_text_is_left_alone(line):
    assert formatted(LogFileFormatter(), line) == line


@pytest.mark.parametrize(
    "line, expected",
    [
        ("danger: wrote /home/dan/log.txt", "danger: wrote /home/{home_directory}/log.txt"),
        ("saved dan_log.txt for Dan", "saved {home_directory}_log.txt for Dan"),
        ("dan", "{home_directory}"),
        ("Jordan and dana", "Jordan and dana"),
    ],
)
def test_home_folder_name_is_masked_only_as_a_whole_name(monkeypatch, line, expected):
    monkeypatch.setattr(sensitive.paths, "get_username", lambda: "dan")
    assert formatted(LogFileFormatter(), line) == expected


@pytest.mark.parametrize(
    "line, expected",
    [
        ("wrote /Users/Dan/log.txt", "wrote /Users/{home_directory}/log.txt"),
        ("wrote /home/DAN", "wrote /home/{home_directory}"),
        (r"wrote C:\Users\DAN\log.txt", r"wrote C:\Users\{home_directory}\log.txt"),
        # a Windows path in a repr has its backslashes doubled
        (r"'C:\\Users\\Dan\\x'", r"'C:\\Users\\{home_directory}\\x'"),
        (r"C:\Users\DaN_old\x", r"C:\Users\{home_directory}_old\x"),
        # not part of a longer name, and not outside a path
        ("/Users/Danielle/x and Dan said", "/Users/Danielle/x and Dan said"),
    ],
)
def test_home_folder_in_a_path_is_masked_whatever_its_case(monkeypatch, line, expected):
    monkeypatch.setattr(sensitive.paths, "get_username", lambda: "dan")
    assert formatted(LogFileFormatter(), line) == expected


def test_tls_seed_is_not_logged(monkeypatch, caplog):
    """The cipher order is seeded with the auth_id (or the username or OS
    user name); the debug line about it must not show it."""
    monkeypatch.setattr(cert, "_CONFIG_CACHE", {})
    monkeypatch.setattr(cert, "_fansly_seed", lambda: None)
    monkeypatch.setattr(
        cert.auth_requests.auth_file, "read_auth", lambda: {"auth_id": AUTH_ID}
    )
    with caplog.at_level(logging.DEBUG, logger="shared"):
        cert.create_custom_ssl_context()
    assert "stable TLS fingerprint" in caplog.text
    assert AUTH_ID[:10] not in caplog.text


def test_a_home_folder_named_like_a_module_leaves_the_line_start_alone(monkeypatch):
    monkeypatch.setattr(sensitive.paths, "get_username", lambda: "media")
    record = logging.LogRecord("shared", logging.INFO, "media.py", 7, "in /home/media/x", None, None, "check")
    formatter = LogFileFormatter(r"\[%(module)s.%(funcName)s:%(lineno)d] %(message)s")
    assert formatter.format(record) == "[media.check:7] in /home/{home_directory}/x"


def test_an_error_after_the_message_is_masked_too():
    try:
        raise ValueError(f"sess={NEW_SESS}")
    except ValueError:
        record = logging.LogRecord("shared", logging.ERROR, __file__, 1, "", None, sys.exc_info())
    assert NEW_SESS not in LogFileFormatter("%(module)s %(message)s").format(record)


def test_a_broken_pattern_is_taken_as_plain_text():
    # it used to hide nothing, and to end every line with the pattern itself
    sensitive.add_sensitive_pattern("secret(value")
    assert formatted(LogFileFormatter(), "a secret(value here") == "a {hidden} here"


def _me(site, account):
    response = SimpleNamespace(status_code=200, json_=lambda: account)
    session = SimpleNamespace(requests=lambda url: contextlib.nullcontext(response))
    if site == "onlyfans":
        onlyfans_me._scraper_user_helper(session)
    else:
        fansly_me.scrape_user(session)


@pytest.mark.parametrize("site", ["onlyfans", "fansly"])
def test_the_account_is_masked_and_nothing_like_it(monkeypatch, site):
    monkeypatch.setattr(fansly_me, "ensure_device_id", lambda c: None)
    monkeypatch.setattr(fansly_me, "parse_me", lambda data: data)
    _me(site, {"isAuth": True, "id": 13579, "username": "a.fan"})
    assert formatted(LogFileFormatter(), "a.fan has ID 13579") == "username has ID userid"
    # a longer number and a name the dot would match are something else
    line = "post 2135790 by abfan"
    assert formatted(LogFileFormatter(), line) == line
