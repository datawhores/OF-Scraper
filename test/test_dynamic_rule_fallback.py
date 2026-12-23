"""Fallback dynamic rule sources.

Given/When/Then:
1. Given the chosen source fails, when a request is signed, then a fallback
   source's rule is used and the source used is logged.
2. Given every source fails, when a request is signed, then
   DynamicRuleUnavailable lists each source's reason, says the auth isn't the
   problem, and nothing is cached, so the next request tries again.
3. Given the chosen source works, then no other source is asked.
4. Given the chosen source sends an unusable rule (incomplete, or obsolete),
   then a fallback source's rule is used.
5. Given every source fails, when the auth is checked, then it's reported as
   couldn't check, not as bad auth.
6. Given every source fails, when a session sends a signed request, then the
   sources are asked once, not again for each retry of the request, nothing is
   sent, and the caller gets DynamicRuleUnavailable.
7. Given digitalcriminals and rafa fail, then xagler is tried last; datawhores
   is an alias that picks digitalcriminals, not a source of its own.
7. Given an unknown rule name reaches the request code, then the
   fallback is used and the log line says why.
8. Given OnlyFans refuses the login check the way it does for a wrong rule,
   then the other sources' rules are tried, the refused one isn't used again
   until it changes, and only if none works is the login called bad.
9. Given no published rule can be used, then the one saved from OnlyFans'
   own site is the last resort, and a warning asks to report it.
"""

import asyncio
import json
import logging
import ssl
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest

import ofscraper.data.api.init as init
import ofscraper.managers.sessionmanager.sessionmanager as sessionmanager
import ofscraper.utils.auth.request as request

URLS = {
    "generic": "DYNAMIC_GENERIC_URL",
    "xagler": "XAGLER_URL",
    "rafa": "RAFA_URL",
    "digitalcriminals": "DIGITALCRIMINALS",
}


def rule(prefix):
    return {
        "static_param": "abc",
        "format": f"{prefix}:{{}}:{{:x}}:2",
        "checksum_indexes": [1, 2],
        "checksum_constant": 3,
    }


def timeout(url):
    return httpx.ConnectTimeout("timed out", request=httpx.Request("GET", url))


def not_found(url):
    req = httpx.Request("GET", url)
    return httpx.HTTPStatusError(
        "not found", request=req, response=httpx.Response(404, request=req)
    )


class NotJson:
    pass


@pytest.fixture
def hosts(monkeypatch):
    """Each source's host answers with replies[source]; requests are recorded.

    A URL that isn't one of these hosts is recorded as the URL itself.
    """
    replies = {}
    asked = []
    by_url = {}
    for source, key in URLS.items():
        url = f"https://{source}.rules.example/rule.json"
        monkeypatch.setenv(key, url)
        by_url[url] = source

    @contextmanager
    def requests(url, *args, **kwargs):
        source = by_url.get(url, url)
        asked.append(source)
        reply = replies[source]
        if isinstance(reply, Exception):
            raise reply
        if reply is NotJson:
            yield SimpleNamespace(
                json_=lambda: json.loads("<html>block page</html>")
            )
            return
        yield SimpleNamespace(json_=lambda: reply)

    @contextmanager
    def get_session(*args, **kwargs):
        yield SimpleNamespace(requests=requests)

    monkeypatch.setattr(
        request.manager,
        "Manager",
        SimpleNamespace(session=SimpleNamespace(get_session=get_session)),
    )
    monkeypatch.setattr(request, "curr_auth", None)
    monkeypatch.setattr(request, "last_check", None)
    monkeypatch.setattr(request, "rejected_rules", [])
    replies["saved"] = request.site_rule.SiteRuleError("none yet")

    def saved():
        asked.append("saved")
        if isinstance(replies["saved"], Exception):
            raise replies["saved"]
        return replies["saved"]

    monkeypatch.setattr(request.site_rule, "saved", saved)
    cached = []
    monkeypatch.setattr(request.cache, "set", lambda *a, **k: cached.append(a))
    return SimpleNamespace(replies=replies, asked=asked, cached=cached)


def choose(monkeypatch, source):
    monkeypatch.setattr(
        request.settings,
        "get_settings",
        lambda: SimpleNamespace(anon=False, dynamic_rules=source),
    )


# 1. the chosen source fails


def test_failed_source_falls_back(hosts, monkeypatch, caplog):
    choose(monkeypatch, "xagler")
    hosts.replies.update(
        xagler=timeout("https://xagler.rules.example/rule.json"),
        digitalcriminals=rule("100"),
    )
    with caplog.at_level(logging.INFO, logger="shared"):
        auth = request.get_request_auth()

    assert auth[1] == "100:{}:{:x}:2"
    assert hosts.asked == ["xagler", "digitalcriminals"]
    assert (
        "Using the digitalcriminals dynamic rule instead (xagler: couldn't reach "
        "xagler.rules.example (timed out))" in caplog.text
    )
    # the fallback's rule is cached like any other
    assert request.curr_auth == auth
    assert hosts.cached


def test_failed_default_source_is_not_tried_twice(hosts, monkeypatch):
    choose(monkeypatch, "dc")
    hosts.replies.update(
        digitalcriminals=not_found("https://digitalcriminals.rules.example/rule.json"),
        rafa=rule("200"),
    )
    auth = request.get_request_auth()

    assert auth[1] == "200:{}:{:x}:2"
    assert hosts.asked == ["digitalcriminals", "rafa"]


def test_xagler_is_the_last_fallback(hosts, monkeypatch, caplog):
    choose(monkeypatch, "dc")
    hosts.replies.update(
        digitalcriminals=not_found("https://digitalcriminals.rules.example/rule.json"),
        rafa=NotJson,
        xagler=rule("400"),
    )
    with caplog.at_level(logging.INFO, logger="shared"):
        auth = request.get_request_auth()

    assert auth[1] == "400:{}:{:x}:2"
    assert hosts.asked == ["digitalcriminals", "rafa", "xagler"]
    assert "Using the xagler dynamic rule instead" in caplog.text


def test_datawhores_picks_digitalcriminals(hosts, monkeypatch, caplog):
    import ofscraper.utils.const as const

    # no longer a source of its own, only an alias
    assert "datawhores" not in const.DYNAMIC_OPTIONS
    choose(monkeypatch, "datawhores")
    hosts.replies.update(digitalcriminals=rule("100"))
    with caplog.at_level(logging.INFO, logger="shared"):
        auth = request.get_request_auth()

    assert auth[1] == "100:{}:{:x}:2"
    assert hosts.asked == ["digitalcriminals"]
    assert "instead" not in caplog.text


def test_unknown_rule_name_falls_back_with_reason(hosts, monkeypatch, caplog):
    choose(monkeypatch, "madeup")
    hosts.replies.update(digitalcriminals=rule("100"))
    with caplog.at_level(logging.INFO, logger="shared"):
        auth = request.get_request_auth()

    assert auth[1] == "100:{}:{:x}:2"
    assert hosts.asked == ["digitalcriminals"]
    assert (
        "Using the digitalcriminals dynamic rule instead (madeup: not a known "
        "dynamic rule)" in caplog.text
    )


def test_manual_rule_not_set_falls_back(hosts, monkeypatch, caplog):
    choose(monkeypatch, "manual")
    monkeypatch.delenv("DYNAMIC_RULE_MANUAL", raising=False)
    monkeypatch.delenv("OFSC_DYNAMIC_RULE_MANUAL", raising=False)
    hosts.replies.update(digitalcriminals=rule("100"))
    with caplog.at_level(logging.INFO, logger="shared"):
        auth = request.get_request_auth()

    assert auth[1] == "100:{}:{:x}:2"
    assert "manual: OFSC_DYNAMIC_RULE_MANUAL isn't set" in caplog.text


# 2. every source fails


def test_no_usable_rule_raises_with_each_reason(hosts, monkeypatch):
    choose(monkeypatch, "xagler")
    hosts.replies.update(
        xagler=timeout("https://xagler.rules.example/rule.json"),
        digitalcriminals=not_found("https://digitalcriminals.rules.example/rule.json"),
        rafa=NotJson,
    )
    with pytest.raises(request.DynamicRuleUnavailable) as raised:
        request.get_request_auth()

    message = str(raised.value)
    assert "xagler: couldn't reach xagler.rules.example (timed out)" in message
    assert "digitalcriminals: digitalcriminals.rules.example returned 404" in message
    assert "rafa: the reply isn't JSON" in message
    assert "This isn't a problem with your auth" in message
    assert [s for s, _ in raised.value.failures] == [
        "xagler",
        "digitalcriminals",
        "rafa",
        "saved",
    ]
    # not cached: the next request asks again
    assert request.curr_auth is None
    assert not hosts.cached
    hosts.asked.clear()
    with pytest.raises(request.DynamicRuleUnavailable):
        request.get_request_auth()
    assert hosts.asked == ["xagler", "digitalcriminals", "rafa", "saved"]


def test_certificate_failure_reason_names_the_certificate():
    cert = ssl.SSLCertVerificationError("certificate verify failed")
    cert.verify_message = "self-signed certificate in certificate chain"
    error = httpx.ConnectError(
        "failed", request=httpx.Request("GET", "https://rafa.rules.example/r")
    )
    error.__cause__ = cert
    assert request.failure_reason(error) == (
        "couldn't verify the certificate of rafa.rules.example "
        "(self-signed certificate in certificate chain)"
    )


# 3. a working source


@pytest.mark.parametrize("source", ["xagler", "rafa", "digitalcriminals"])
def test_working_source_asks_no_other(hosts, monkeypatch, caplog, source):
    choose(monkeypatch, source)
    hosts.replies[source] = rule("300")
    with caplog.at_level(logging.INFO, logger="shared"):
        auth = request.get_request_auth()

    assert auth == ("abc", "300:{}:{:x}:2", [1, 2], 3)
    assert hosts.asked == [source]
    assert "instead" not in caplog.text


# 4. an unusable rule


OBSOLETE_PREFIX_RULE = {
    "static_param": "abc",
    "prefix": "26974",
    "suffix": "2",
    "checksum_indexes": [1, 2],
    "checksum_constant": 3,
}


@pytest.mark.parametrize(
    "reply,reason",
    [
        ({"static_param": "abc"}, "unusable rule: missing format"),
        (OBSOLETE_PREFIX_RULE, "unusable rule: obsolete"),
        (rule("26974"), "unusable rule: obsolete"),
    ],
    ids=["incomplete", "obsolete-prefix", "obsolete-format"],
)
def test_unusable_rule_falls_back(hosts, monkeypatch, caplog, reply, reason):
    # e.g. a generic URL still pointed at an old rule
    choose(monkeypatch, "generic")
    hosts.replies.update(generic=reply, digitalcriminals=rule("100"))
    with caplog.at_level(logging.INFO, logger="shared"):
        auth = request.get_request_auth()

    assert auth[1] == "100:{}:{:x}:2"
    assert f"generic: {reason}" in caplog.text


def test_check_rule_rejects_the_obsolete_rule():
    for content in (OBSOLETE_PREFIX_RULE, rule("26974")):
        with pytest.raises(request.UnusableDynamicRule, match="obsolete"):
            request.check_rule(content)
    request.check_rule(rule("100"))


# 5. the auth check


def test_auth_check_reports_no_rule_as_unavailable(hosts, monkeypatch, caplog):
    choose(monkeypatch, "xagler")
    monkeypatch.setattr(init.log, "traceback_", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(init.sites, "is_fansly", lambda: False)
    for source in ["xagler", *request.FALLBACK_SOURCES]:
        hosts.replies[source] = timeout(f"https://{source}.rules.example/rule.json")

    with caplog.at_level(logging.INFO, logger="shared"):
        assert init.getstatus() == "UNAVAILABLE"
    assert "This isn't a problem with your auth" in caplog.text


# 6. a signed request through a session


QUIET = SimpleNamespace(traceback_=lambda *a, **k: None, debug=lambda *a, **k: None)


@pytest.fixture
def all_sources_down(hosts, monkeypatch):
    monkeypatch.setattr(
        request.settings,
        "get_settings",
        lambda: SimpleNamespace(
            anon=True,
            dynamic_rules="digitalcriminals",
            ssl_verify="false",
            cached_disabled=True,
        ),
    )
    monkeypatch.setattr(sessionmanager.sites, "is_fansly", lambda: False)
    for source in request.FALLBACK_SOURCES:
        hosts.replies[source] = timeout(f"https://{source}.rules.example/rule.json")
    return hosts


def session(**kwargs):
    return sessionmanager.sessionManager(
        retries=3, wait_min=0, wait_max=0, log=QUIET, **kwargs
    )


def test_signed_request_asks_the_sources_once(all_sources_down, monkeypatch):
    sent = []
    monkeypatch.setattr(
        sessionmanager.sessionManager,
        "_httpx_funct",
        lambda self, *a, **k: sent.append(1),
    )
    with session() as c:
        with pytest.raises(request.DynamicRuleUnavailable):
            with c.requests(
                url="https://api.example/x", actions=[sessionmanager.SIGN]
            ):
                pass

    assert all_sources_down.asked == [*request.FALLBACK_SOURCES, request.LAST_RESORT]
    assert not sent


def test_signed_async_request_asks_the_sources_once(all_sources_down, monkeypatch):
    sent = []

    async def aio_funct(self, *a, **k):
        sent.append(1)

    monkeypatch.setattr(sessionmanager.sessionManager, "_aio_funct", aio_funct)

    async def run():
        async with session() as c:
            async with c.requests_async(
                url="https://api.example/x", actions=[sessionmanager.SIGN]
            ):
                pass

    with pytest.raises(request.DynamicRuleUnavailable):
        asyncio.run(run())

    assert all_sources_down.asked == [*request.FALLBACK_SOURCES, request.LAST_RESORT]
    assert not sent


# 8. OnlyFans refuses a complete rule: "Please refresh the page", the
#    answer a correct login got with one wrong number in the rule


def refused(code=401, message="Please refresh the page"):
    req = httpx.Request("GET", "https://onlyfans.com/api2/v2/users/me")
    return httpx.HTTPStatusError(
        "refused",
        request=req,
        response=httpx.Response(
            400, request=req, json={"error": {"code": code, "message": message}}
        ),
    )


@pytest.fixture
def onlyfans(hosts, monkeypatch):
    """/me answers by the rule the request is signed with; the checks are recorded."""
    state = SimpleNamespace(accepts=set(), checks=[], logged_in=True, error=refused)
    monkeypatch.setattr(request, "rejected_rules", [], raising=False)
    monkeypatch.setattr(init.sites, "is_fansly", lambda: False)
    monkeypatch.setattr(init.log, "traceback_", lambda *a, **k: None, raising=False)

    def scrape_user():
        prefix = request.get_request_auth()[1].split(":")[0]
        state.checks.append(prefix)
        if prefix not in state.accepts:
            raise state.error()
        return {"isAuth": state.logged_in}

    monkeypatch.setattr(init.me, "scrape_user", scrape_user)
    choose(monkeypatch, "digitalcriminals")
    hosts.replies.update(digitalcriminals=rule("1"), rafa=rule("2"), xagler=rule("3"))
    return state


def test_a_refused_rule_is_replaced_by_another_sources(onlyfans, caplog):
    onlyfans.accepts = {"2"}
    with caplog.at_level(logging.INFO, logger="shared"):
        assert init.auth_status() == ("UP", None)
    assert onlyfans.checks == ["1", "2"]
    assert request.last_attempt["used"] == "rafa"
    assert "OnlyFans refused the digitalcriminals dynamic rule" in caplog.text


def test_the_refused_rule_isnt_used_again_when_the_rule_is_fetched_anew(onlyfans, hosts, monkeypatch):
    onlyfans.accepts = {"2"}
    init.auth_status()
    monkeypatch.setattr(request, "last_check", None)
    assert request.get_request_auth()[1].startswith("2:")
    # its source has a new rule: used again
    hosts.replies["digitalcriminals"] = rule("4")
    monkeypatch.setattr(request, "last_check", None)
    assert request.get_request_auth()[1].startswith("4:")


def test_a_bad_login_is_still_a_bad_login(onlyfans):
    assert init.auth_status() == ("DOWN", None)
    assert onlyfans.checks == ["1", "2", "3"]
    # the rules weren't the problem: the chosen source's is used again
    assert request.rejected_rules == []
    assert request.get_request_auth()[1].startswith("1:")


def test_sources_with_the_same_rule_cost_no_extra_login_checks(onlyfans, hosts):
    hosts.replies.update(rafa=rule("1"), xagler=rule("1"))
    assert init.auth_status() == ("DOWN", None)
    assert onlyfans.checks == ["1"]


def test_a_rule_that_works_for_a_logged_out_session_is_kept(onlyfans):
    onlyfans.accepts, onlyfans.logged_in = {"2"}, False
    assert init.auth_status() == ("DOWN", None)
    assert onlyfans.checks == ["1", "2"]


def test_other_answers_dont_try_other_rules(onlyfans):
    onlyfans.error = lambda: refused(301, "Wrong user.")
    assert init.auth_status() == ("DOWN", None)
    assert onlyfans.checks == ["1"]


def test_a_network_failure_with_another_rule_blames_the_network(onlyfans, monkeypatch):
    answers = iter([refused(), timeout("https://onlyfans.com/api2/v2/users/me")])

    def scrape_user():
        request.get_request_auth()
        raise next(answers)

    monkeypatch.setattr(init.me, "scrape_user", scrape_user)
    status, message = init.auth_status()
    assert status == "UNAVAILABLE" and message
    assert request.rejected_rules == []


def test_a_refused_login_leaves_the_rule_report_as_it_was(onlyfans):
    """--doctor names the rule in use and the sources that failed."""
    request.get_request_auth()
    before = dict(request.last_attempt)
    onlyfans.accepts = set()
    assert request.with_other_rules(init.me.scrape_user, lambda e: True) is None
    assert request.last_attempt == before


# 9. the last resort

REPORT = "Please report this"


def test_the_saved_rule_is_used_last_when_every_source_is_down(hosts, monkeypatch, caplog):
    choose(monkeypatch, "xagler")
    for source in ["xagler", *request.FALLBACK_SOURCES]:
        hosts.replies[source] = timeout(f"https://{source}.rules.example/rule.json")
    hosts.replies["saved"] = rule("9")
    with caplog.at_level(logging.INFO, logger="shared"):
        assert request.get_request_auth()[1].startswith("9:")
    assert hosts.asked == ["xagler", "digitalcriminals", "rafa", "saved"]
    assert request.last_attempt["used"] == "saved"
    assert [r.levelname for r in caplog.records if REPORT in r.getMessage()] == ["WARNING"]


def test_the_saved_rule_is_used_last_when_onlyfans_refuses_every_rule(onlyfans, hosts, caplog):
    onlyfans.accepts = {"9"}
    hosts.replies["saved"] = rule("9")
    with caplog.at_level(logging.INFO, logger="shared"):
        assert init.auth_status() == ("UP", None)
    assert onlyfans.checks == ["1", "2", "3", "9"]
    assert [r.levelname for r in caplog.records if REPORT in r.getMessage()] == ["WARNING"]


def test_a_working_source_never_leads_to_the_saved_rule(onlyfans, hosts):
    onlyfans.accepts = {"3"}
    init.auth_status()
    assert "saved" not in hosts.asked


def test_a_bad_login_isnt_reported_as_outdated_rules(onlyfans, hosts, caplog):
    hosts.replies["saved"] = rule("9")
    with caplog.at_level(logging.INFO, logger="shared"):
        assert init.auth_status() == ("DOWN", None)
    assert onlyfans.checks == ["1", "2", "3", "9"]
    assert REPORT not in caplog.text


@pytest.mark.parametrize(
    "fmt",
    [
        "{0:999999999}:{:x}",
        "1:{0:>99999999}:{1:x}:2",
        "1:{}:{:x}:2\r\nx: y",
        "1:{}:2",
        "1:{0.__class__}:{:x}:2",
        "1:{}:{:x}:" + "2" * 500,
    ],
)
def test_a_format_that_could_do_more_than_sign_is_refused(fmt):
    rule = {
        "static_param": "S",
        "format": fmt,
        "checksum_indexes": [1],
        "checksum_constant": 3,
    }
    with pytest.raises(request.UnusableDynamicRule, match="format"):
        request.request_auth_helper_picker(rule)
    suffixed = {**rule, "prefix": "1", "suffix": fmt}
    with pytest.raises(request.UnusableDynamicRule, match="format"):
        request.request_auth_helper_picker(suffixed)
