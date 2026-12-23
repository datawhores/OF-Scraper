"""The dynamic rule read from OnlyFans' own signing script (site_rule.py).

The scripts here are made up, in the form the site's has.
"""

import hashlib

import httpx
import pytest

import ofscraper.managers.manager as manager
from ofscraper.utils.auth import site_rule

pytest.importorskip("quickjs")

PAGE = """<script src=https://static2.onlyfans.com/static/prod/f/1-a/2313.js></script>
<script src=https://static2.onlyfans.com/static/prod/f/1-a/chunk-vendors-0a.js></script>
<script src="https://static2.onlyfans.com/static/prod/f/1-a/app.js"></script>
<script src="https://static2.onlyfans.com.example.com/77.js"></script>"""
SIGNER = """
(self.webpackChunkof_vue = self.webpackChunkof_vue || []).push([[7], { 7: function (m, e, o) {
  var push = o(1), sha = o(2), get = o(3), store = o(4); o.n(push);
  e.A = function (config) {
    var url = o.n(get)()(config, "url", ""), t = +new Date(), u = o.n(get)()(store.A, "getters.auth/authUserId", null);
    get(window, "navigator.userAgent", null);
    var h = o.n(sha)()(["SECRET", t, url, u || 0].join("\\n"));
    return { time: t, sign: ["777", h, Math.abs(SUM).toString(16), "abc"].join(":") };
  };
} }]);
"""
SUM = "h[83 % h.length].charCodeAt(0) + 5 + h[3].charCodeAt(0) - 900 + h[0].charCodeAt(0)"


def read(source, page=PAGE):
    asked = []

    def get_text(url):
        asked.append(url)
        return source

    try:
        return site_rule.read(page, get_text), asked
    except site_rule.SiteRuleError as e:
        return str(e), asked


def test_the_rule_signs_as_the_script_does():
    rule, asked = read(SIGNER.replace("SUM", SUM))
    assert rule == {
        "static_param": "SECRET",
        "format": "777:{}:{:x}:abc",
        "checksum_indexes": [0, 3, 3],
        "checksum_constant": -895,
    }
    assert asked == ["https://static2.onlyfans.com/static/prod/f/1-a/2313.js"]
    hashed = hashlib.sha1(b"x", usedforsecurity=False).hexdigest()
    assert rule["format"].format(hashed, 1).startswith(f"777:{hashed}:1:")


@pytest.mark.parametrize("source, reason", [
    # another checksum than a sum, another text, another form
    (SIGNER.replace("SUM", "h.charCodeAt(0) * h.charCodeAt(1)"), "doesn't sign as the site does"),
    (SIGNER.replace("SUM", SUM).replace("url, u || 0]", "url]"), "another text"),
    (SIGNER.replace("SUM", SUM).replace(', "abc"]', "]"), "another form"),
    ("var nothing = 1;", "doesn't sign as expected"),
    ("throw new Error('x')", "couldn't be run"),
    ("x" * (site_rule.MAX_SCRIPT + 1), "no signing script"),
])
def test_a_script_that_signs_another_way_gives_no_rule(source, reason):
    assert reason in read(source)[0]


def test_a_page_without_the_script_gives_no_rule():
    answer, asked = read(SIGNER, page="<html>blocked</html>")
    assert "no signing script" in answer and asked == []


def test_the_rule_of_a_login_is_kept_for_later(monkeypatch, tmp_path):
    monkeypatch.setattr(site_rule.common_paths, "get_config_home", lambda: tmp_path)
    with pytest.raises(site_rule.SiteRuleError, match="none yet"):
        site_rule.saved()
    monkeypatch.setattr(site_rule, "_get_text", lambda url: SIGNER.replace("SUM", SUM))
    site_rule.keep(PAGE)
    assert site_rule.saved()["static_param"] == "SECRET"
    # a later login that finds none keeps it, and isn't stopped by it

    def down(url):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(site_rule, "_get_text", down)
    site_rule.keep(PAGE)
    site_rule.keep("")
    assert site_rule.saved()["static_param"] == "SECRET"


@pytest.mark.parametrize("status", [200, 403, 503])
def test_a_first_login_goes_on_whatever_the_site_answers(monkeypatch, tmp_path, status):
    """It comes before the app's session exists."""
    monkeypatch.setattr(manager, "Manager", None)
    monkeypatch.setattr(site_rule.common_paths, "get_config_home", lambda: tmp_path)

    def get(url, **_):
        text = SIGNER.replace("SUM", SUM) if status == 200 else "maintenance"
        return httpx.Response(status, text=text, request=httpx.Request("GET", url))

    monkeypatch.setattr(site_rule.httpx, "get", get)
    site_rule.keep(PAGE)
    assert (tmp_path / site_rule.FILE).exists() is (status == 200)


def test_the_script_can_reach_nothing():
    names = ("fetch", "XMLHttpRequest", "WebSocket", "require", "process", "std", "os", "setTimeout")
    assert site_rule._run("[" + ",".join(f"typeof {n}" for n in names) + "].join()") == ",".join(["undefined"] * len(names))


def test_without_the_engine_theres_a_reason(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "quickjs", None)
    assert "quickjs-ng" in read(SIGNER.replace("SUM", SUM))[0]
