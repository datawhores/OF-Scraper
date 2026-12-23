"""Read the rule that signs requests from OnlyFans' own website.

The last resort, for when no published dynamic rule works. Every browser gets
the code that signs, as a small script the home page links to. The site only
gives that page to a browser, so the script's address is taken from the window
of a browser login, and the rule is saved for later: OnlyFans accepts one for
months.

The script is scrambled, but it doesn't have to be understood: it runs in a
JavaScript engine that reaches neither the network nor files, with a hash
function of ours. That one sees the text to hash, which starts with the secret,
and answers with hashes chosen to show which characters the checksum adds up.
"""

import json
import logging
import pathlib
import re
import secrets

import httpx

import ofscraper.utils.paths.common as common_paths

log = logging.getLogger("shared")

FILE = "signing_rule.json"  # in the config folder. The same for every account, so nothing private
LENGTH = 40  # of a SHA-1 in hex
MAX_SCRIPT = 200_000  # characters; the signing script has about 10,000
SCRIPTS = 3
_SCRIPT = re.compile(r"https://static\d*\.onlyfans\.com/[\w./-]+\.js")
_URL, _USER = "/api2/v2/a-path", "123456"

# Stands in for the site's own loader. The signing module asks for others by
# number: a hash function, called with the text, and lodash's get, called with an
# object, a path and a default. One function does for all of them.
_BEFORE = """
var window = globalThis, self = globalThis, chunks = [], answer = "", text = "";
self.webpackChunkof_vue = { push: function (chunk) { chunks.push(chunk[1]); } };
function part(object, path, other) {
  if (arguments.length === 1) { text = String(object); return answer; }
  return /url/i.test(path) ? URL_ : /user_?id/i.test(path) ? USER_ : other;
}
function load() { return part; }
load.n = function (module) { return function () { return module; }; };
load.d = load.r = function () {};
"""
_AFTER = """
(function () {
  function signs(make, hash) {
    answer = hash;
    var made = make({ url: URL_ });
    return { sign: String(made.sign), time: String(made.time), text: text };
  }
  for (var chunk of chunks) for (var id in chunk) try {
    var found = {};
    chunk[id]({ exports: found }, found, load);
    for (var name in found) if (typeof found[name] === "function") {
      if (signs(found[name], HASHES[0]).sign.split(":")[1] !== HASHES[0]) continue;
      return JSON.stringify(HASHES.map(function (hash) { return signs(found[name], hash); }));
    }
  } catch (error) {}
  return "null";
})()
"""


class SiteRuleError(ValueError):
    """The site's signing script couldn't be found or understood."""


def script_urls(page: str) -> list:
    """The scripts named in ``page`` that may sign: the numbered ones first, without the libraries and the app itself."""
    urls = dict.fromkeys(_SCRIPT.findall(page))
    own = [url for url in urls if not re.match(r"chunk-|app\b", url.rsplit("/", 1)[1])]
    return sorted(own, key=lambda url: not re.fullmatch(r"\d+\.js", url.rsplit("/", 1)[1]))[:SCRIPTS]


def script(source: str, hashes: list) -> str:
    """The program that signs once with each of ``hashes`` and gives the answers as JSON."""
    names = f"var URL_ = {json.dumps(_URL)}, USER_ = {json.dumps(_USER)}, HASHES = {json.dumps(hashes)};"
    return "\n".join((names, _BEFORE, source, ";", _AFTER))


def probes() -> list:
    """Hashes that show what each place adds: all places low, then each one high by itself. Then real ones, to compare."""
    low, high = chr(1000), chr(2000)
    chosen = [low * LENGTH, *(low * i + high + low * (LENGTH - 1 - i) for i in range(LENGTH))]
    return chosen + [secrets.token_hex(LENGTH // 2) for _ in range(50)]


def rule_from(answers: str, hashes: list) -> dict:
    """The dynamic rule that gives the same signs as the site's script did for ``hashes``."""
    signed = json.loads(answers)
    if not signed:
        raise SiteRuleError("the site's script doesn't sign as expected")
    lines = signed[0]["text"].split("\n")
    if len(lines) != 4 or lines[1:] != [signed[0]["time"], _URL, _USER]:
        raise SiteRuleError("the site signs another text than expected")
    fields = [answer["sign"].split(":") for answer in signed]
    if any(len(field) != 4 for field in fields):
        raise SiteRuleError("the site's sign has another form than expected")
    base, *each = (int(field[2], 16) for field in fields[: LENGTH + 1])
    indexes = [i for i, total in enumerate(each) for _ in range((total - base) // 1000)]
    constant = base - 1000 * len(indexes)
    prefix, suffix = fields[0][0], fields[0][3]
    for hashed, answer in zip(hashes, signed):
        checksum = abs(sum(ord(hashed[i]) for i in indexes) + constant)
        if answer["sign"] != f"{prefix}:{hashed}:{checksum:x}:{suffix}":
            raise SiteRuleError("the rule found doesn't sign as the site does")
    return {
        "static_param": lines[0],
        "format": f"{prefix}:{{}}:{{:x}}:{suffix}",
        "checksum_indexes": indexes,
        "checksum_constant": constant,
    }


def _run(program: str) -> str:
    try:
        import quickjs
    except ImportError:
        raise SiteRuleError("the quickjs-ng package isn't available on this system") from None
    engine = quickjs.Context()
    engine.set_memory_limit(64 * 1024 * 1024)
    engine.set_time_limit(5)
    try:
        return engine.eval(program)
    except quickjs.JSException as e:
        raise SiteRuleError("the site's script couldn't be run") from e


def read(page: str, get_text) -> dict:
    """The rule of the site whose home page has these scripts. ``get_text`` gives the text at a URL."""
    problem = SiteRuleError("no signing script found")
    for url in script_urls(page):
        source = get_text(url)
        if len(source) > MAX_SCRIPT:
            continue
        hashes = probes()
        try:
            return rule_from(_run(script(source, hashes)), hashes)
        except SiteRuleError as e:
            problem = e
    raise problem


def _get_text(url):
    # not the app's session: the first login comes before there is one, and it
    # ends the run when OnlyFans is down
    return httpx.get(url, timeout=10).raise_for_status().text


def _file() -> pathlib.Path:
    return pathlib.Path(common_paths.get_config_home(), FILE)


def keep(page: str):
    """Save the rule of the page a browser login had open. The login goes on without it."""
    try:
        rule = read(page, _get_text)
        _file().write_text(json.dumps(rule), encoding="utf-8")
    except (httpx.HTTPError, OSError, ValueError) as e:
        log.debug(f"No signing rule saved from the login window: {e or type(e).__name__}")
    else:
        log.debug("Saved a signing rule from the login window")


def saved() -> dict:
    try:
        return json.loads(_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SiteRuleError("none yet, logging in with a browser window saves one") from None
